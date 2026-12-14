import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { createHmac } from 'node:crypto'

const flow = JSON.parse(readFileSync(new URL('../../flows/n8n/04-signed-hr-trigger.json', import.meta.url), 'utf8'))
const get = name => flow.nodes.find(n => n.name === name)
const run = (name, json) => Function('$input', get(name).parameters.jsCode)({ first: () => ({ json }) })[0].json
const event = {event_id:'hr-001', data:{name:'Synthetic Hire',email:'hire@example.test',department:'IT'}}

test('signed bridge retains exact body and stable event identity', () => {
  const item = run('Validate and encode', {body:event})
  assert.deepEqual(JSON.parse(item.rawBody), event)
  assert.equal(item.signedValue, item.timestamp + '.' + item.rawBody)
  assert.match(createHmac('sha256','synthetic').update(item.signedValue).digest('hex'), /^[a-f0-9]{64}$/)
  assert.throws(() => run('Validate and encode',{body:{...event, tenant:'other'}}))
  assert.equal(get('Authenticated HR webhook').parameters.authentication,'headerAuth')
  assert.equal(get('Sign exact bytes').typeVersion,2)
  assert.equal(get('Sign exact bytes').credentials.crypto.id,'REPLACE_ME')
  const send = get('Send signed trigger')
  assert.equal(send.parameters.contentType,'raw')
  assert.equal(send.parameters.body,"={{ $('Validate and encode').first().json.rawBody }}")
  assert.equal(send.parameters.options.redirect.redirect.followRedirects,false)
  assert.equal(flow.active,false)
})

test('signed bridge distinguishes accepted receipt from failure', () => {
  for (const body of [
    {status:'queued',delivery_id:4},
    {status:'replayed',delivery_id:4,delivery_status:'succeeded'}
  ]) assert.equal(run('Classify receipt',{statusCode:200,body}).httpStatus,202)
  assert.equal(run('Classify receipt',{statusCode:200,body:{status:'replayed',delivery_id:4,delivery_status:'failed'}}).httpStatus,409)
  assert.equal(run('Classify receipt',{statusCode:429,body:{secret:'private'}}).httpStatus,503)
  assert.equal(run('Classify receipt',{statusCode:401,body:{}}).httpStatus,502)
  assert.equal(run('Classify receipt',{statusCode:200,body:{status:'queued',delivery_id:true}}).httpStatus,502)
})
