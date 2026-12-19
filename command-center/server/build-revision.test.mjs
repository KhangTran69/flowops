import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { readRevision, writeRevision } from './build-revision.mjs'

test('console revision belongs to the packaged distribution', () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'flowops-build-'))
  try {
    assert.equal(readRevision(directory), null)
    writeRevision(directory, 'a'.repeat(40))
    assert.equal(readRevision(directory), 'a'.repeat(40))
    assert.throws(() => writeRevision(directory, 'invalid'))
    assert.equal(readRevision(directory), 'a'.repeat(40))
    writeRevision(directory, '')
    assert.equal(readRevision(directory), null)
    writeFileSync(path.join(directory, '.flowops-build-revision'), 'a'.repeat(40) + '\n\n')
    assert.equal(readRevision(directory), null)
  } finally { rmSync(directory, { recursive: true, force: true }) }
})
