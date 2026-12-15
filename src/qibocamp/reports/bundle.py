"""What a report's zip holds, and the zip itself, streamed as it is written.

A download used to be compressed whole into memory before its first byte
left: a session of 600 MB took twenty seconds of silence and as much memory
as its archive, and was then sent a line at a time — hundreds of thousands
of chunks of a few hundred bytes. Here the archive is written to a sink that
is emptied every megabyte, so sending starts at once, and runs alongside the
compression.

A report can also be cut to some of its protocol runs — the folders of its
`data/` — as when a single run of a long session is to be shared: only their
folders go, and what lists the runs (`history.json`, the `stats` of
`meta.json`, the cached plots of `report/`) lists only them, so the slice is
a report of its own, shown as the original showed those runs.

A lean zip leaves out the standalone exports of a run's plots — the
`data/<run>/report-*.html` the Qibocal agent writes, each embedding all of
Plotly: no server reads them, which draws its plots from the run's data or
its cached `report/`, and they were three quarters of a session's archive.
"""

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from fastapi import HTTPException

# Already compressed: deflating them again costs time and gains nothing. Not
# `.npz`: Qibocal saves its data with `numpy.savez`, which does not compress.
STORED_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".zip", ".gz", ".xz", ".bz2", ".zst"}
)
# How much is sent at a time: large enough for few, cheap, network writes.
CHUNK_SIZE = 1 << 20

Entry = tuple[str, Path | bytes]

# The standalone exports of a run's plots, which a lean zip leaves out.
_EXPORT = re.compile(r"report-[^/]*\.html")


def is_plot_export(parts: Sequence[str]) -> bool:
    """Whether the file at `parts`, relative to the report, is a standalone
    export of a run's plots: `data/<run>/report-*.html`."""
    return len(parts) == 3 and parts[0] == "data" and _EXPORT.fullmatch(parts[2]) is not None


class _Sink:
    """A write-only file for `zipfile`: what is written, until it is taken."""

    def __init__(self) -> None:
        self.parts: list[bytes] = []
        self.size = 0

    def write(self, data) -> int:
        self.parts.append(bytes(data))
        self.size += len(data)
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self.parts)
        self.parts, self.size = [], 0
        return data


def stream_zip(entries: Iterable[Entry], chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]:
    """The zip of `entries` — names in the archive, with a file or the bytes
    to hold — in chunks of about `chunk_size`, as it is written.

    The sink cannot seek, so each member carries its sizes after its data,
    as any unzip reads them; large members get their Zip64 fields.
    """
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, source in entries:
            if isinstance(source, bytes):
                archive.writestr(name, source)
            else:
                info = zipfile.ZipInfo.from_file(source, name)
                stored = source.suffix.lower() in STORED_SUFFIXES
                info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
                with open(source, "rb") as src, archive.open(info, "w") as dst:
                    while piece := src.read(chunk_size):
                        dst.write(piece)
                        if sink.size >= chunk_size:
                            yield sink.take()
            if sink.size >= chunk_size:
                yield sink.take()
    if sink.size:
        yield sink.take()


def directory_entries(directory: Path, prefix: str = "") -> list[Entry]:
    """Every file under `directory`, named under `prefix` in the archive."""
    return [
        (f"{prefix}/{rel}" if prefix else rel, path)
        for path in sorted(directory.rglob("*"))
        if path.is_file() and (rel := path.relative_to(directory).as_posix())
    ]


def protocol_runs(report_dir: Path) -> list[str]:
    """The runs a report can be cut to: its `data/` folders, and the protocols
    of its cached report, for a report that kept only those."""
    runs = []
    data = report_dir / "data"
    if data.is_dir():
        runs = [p.name for p in sorted(data.iterdir()) if p.is_dir() and not p.name.startswith(".")]
    cached = report_dir / "report" / "protocols.json"
    try:
        listed = json.loads(cached.read_text(encoding="utf-8")) if cached.is_file() else []
    except (OSError, ValueError):
        listed = []
    if isinstance(listed, list):
        runs += [p["id"] for p in listed if isinstance(p, dict) and isinstance(p.get("id"), str)]
    return list(dict.fromkeys(runs))


def _run_id(item) -> str | None:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        found = item.get("id") or item.get("task") or item.get("name")
        return str(found).strip() if found else None
    return None


def _json_bytes(value) -> bytes:
    return json.dumps(value, indent=4).encode()


def _sliced(path: Path, in_report: bool, keep: set[str]) -> bytes | None:
    """The file at `path` listing only the runs in `keep`; None when it is
    not one of the files that list runs, and goes as it is. `in_report`
    tells a file of the `report/` cache from one beside it."""
    name = path.name
    try:
        if name == "history.json":
            history = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(history, list):
                return _json_bytes([item for item in history if _run_id(item) in keep])
            if isinstance(history, dict):
                return _json_bytes({k: v for k, v in history.items() if k in keep})
        elif name == "meta.json":
            meta = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and isinstance(meta.get("stats"), dict):
                meta["stats"] = {k: v for k, v in meta["stats"].items() if k in keep}
            return _json_bytes(meta)
        elif in_report and name == "protocols.json":
            cached = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(cached, list):
                return json.dumps([p for p in cached if isinstance(p, dict) and p.get("id") in keep]).encode()
        elif in_report and name == ".live-inputs.json":
            known = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(known, dict):
                return json.dumps({k: v for k, v in known.items() if k in keep}).encode()
    except (OSError, ValueError):
        return None
    return None


def report_entries(
    report_dir: Path, prefix: str, protocols: Sequence[str] | None = None, *, lean: bool = False
) -> list[Entry]:
    """The files of a report, all of them or only those of some protocol runs;
    `lean`, without the standalone exports of their plots.

    Asked for runs it does not have, it answers 400 naming them, before any
    byte is sent.
    """
    if not protocols:
        entries = directory_entries(report_dir, prefix)
        if lean:
            skip = len(Path(prefix).parts)
            entries = [(name, src) for name, src in entries if not is_plot_export(Path(name).parts[skip:])]
        return entries
    keep = set(protocols)
    unknown = sorted(keep - set(protocol_runs(report_dir)))
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"No protocol run {', '.join(unknown)} in this report.",
        )
    entries: list[Entry] = []
    for path in sorted(report_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(report_dir)
        parts = rel.parts
        # The folders of the runs left out, whatever they hold.
        if parts[0] == "data" and len(parts) > 2 and parts[1] not in keep:
            continue
        if lean and is_plot_export(parts):
            continue
        name = f"{prefix}/{rel.as_posix()}"
        in_report = len(parts) == 2 and parts[0] == "report"
        if (len(parts) == 1 or in_report) and (sliced := _sliced(path, in_report, keep)) is not None:
            entries.append((name, sliced))
            continue
        # The cached plots of a protocol left out, in a report of one file each.
        if in_report and path.suffix == ".json" and path.name not in (
            "meta.json", "history.json", "notes.json", "protocols.json"
        ) and not path.name.startswith("."):
            try:
                cached_id = json.loads(path.read_text(encoding="utf-8")).get("id")
            except (OSError, ValueError, AttributeError):
                cached_id = None
            if cached_id is not None and cached_id not in keep:
                continue
        entries.append((name, path))
    return entries
