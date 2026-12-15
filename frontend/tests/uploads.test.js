import assert from 'node:assert/strict'
import { test } from 'node:test'

import { canSendDirectly, reportArchivePath, sendOutcome, uploadDestinations, uploadFailure, uploadState } from '../src/utils/uploads.js'

test('a report goes to any registered server but its own', () => {
  const servers = [{ id: 'a', url: 'http://a.example/' }, { id: 'b', url: 'http://b.example' }, { id: 'c' }]
  assert.deepEqual(uploadDestinations(servers, { url: 'http://a.example' }).map(server => server.id), ['b'])
  assert.deepEqual(uploadDestinations(servers, null).map(server => server.id), ['a', 'b'])
})

test('a destination is ready, wants a sign-in, or refuses', () => {
  assert.equal(uploadState({ accepted: true, auth_enabled: false }).state, 'ready')
  assert.equal(uploadState({ accepted: true, auth_enabled: true }).state, 'ready')
  assert.equal(uploadState({ accepted: false, auth_enabled: true }, { registered: false }).state, 'sign-in')
  assert.match(uploadState({ accepted: false, auth_enabled: true }, { registered: false }).text, /register it/)
  assert.equal(uploadState({ accepted: false, auth_enabled: true }, { registered: true, signedIn: false }).state, 'sign-in')
  assert.equal(uploadState({ accepted: false, auth_enabled: true }, { registered: true, signedIn: true }).state, 'refused')
  assert.equal(uploadState(null).state, 'unreachable')
})

test('a failed upload says why', () => {
  assert.equal(uploadFailure(409, 'A report named run is already on this server.'), 'A report named run is already on this server.')
  assert.equal(uploadFailure(403), 'Your account may not upload there.')
  assert.equal(uploadFailure(500), 'The server answered 500.')
})

test('a report is uploaded whole, or cut to some of its protocol runs', () => {
  assert.equal(reportArchivePath('sessions/abc'), '/api/reports/sessions%2Fabc/download/full')
  assert.equal(reportArchivePath('r', []), '/api/reports/r/download/full')
  assert.equal(
    reportArchivePath('r', ['twpa_frequency_offset-0', 'rabi-1', 'rabi-1', '']),
    '/api/reports/r/download/full?protocols=twpa_frequency_offset-0&protocols=rabi-1'
  )
  assert.equal(reportArchivePath('r', [], { lean: true }), '/api/reports/r/download/full?lean=true')
  assert.equal(reportArchivePath('r', ['a-0'], { lean: true }), '/api/reports/r/download/full?protocols=a-0&lean=true')
})

test('a report is sent from server to server when both can, and the address is no loopback', () => {
  const source = ['uploads', 'send']
  const destination = ['uploads', 'upload-tickets']
  assert.equal(canSendDirectly(source, destination, 'https://reports.qrccluster.com'), true)
  assert.equal(canSendDirectly(source, destination, 'reports.example:8000'), true)
  for (const url of ['http://localhost:60777', 'http://127.0.0.1:8000', 'http://[::1]:8000', '']) {
    assert.equal(canSendDirectly(source, destination, url), false, url)
  }
  assert.equal(canSendDirectly(['uploads'], destination, 'https://a.example'), false)
  assert.equal(canSendDirectly(source, ['uploads'], 'https://a.example'), false)
})

test('a direct send is done, failed for good, or relayed instead', () => {
  assert.equal(sendOutcome(200, { id: 'r', name: 'r' }).state, 'done')
  const taken = sendOutcome(502, { detail: { status: 409, detail: 'A report named r is already on this server.' } })
  assert.deepEqual(taken, { state: 'failed', text: 'A report named r is already on this server.' })
  assert.equal(sendOutcome(502, { detail: { status: 401, detail: 'The upload ticket is not valid' } }).state, 'relay')
  for (const status of [504, 404, 405, 400, 403, 500]) assert.equal(sendOutcome(status, { detail: 'x' }).state, 'relay', String(status))
})
