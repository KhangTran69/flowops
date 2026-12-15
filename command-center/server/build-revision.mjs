import { readFileSync, rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'

const marker = directory => path.join(directory, '.flowops-build-revision')
const valid = value => typeof value === 'string' && value.length === 40 && /^[0-9a-f]{40}$/.test(value)

export function readRevision(directory) {
  try {
    const raw = readFileSync(marker(directory), 'utf8')
    const revision = raw.endsWith('\n') ? raw.slice(0, -1) : raw
    return valid(revision) ? revision : null
  } catch { return null }
}

export function writeRevision(directory, revision) {
  if (revision && !valid(revision)) throw new Error('Expected full lowercase build revision.')
  rmSync(marker(directory), { force: true })
  if (revision) writeFileSync(marker(directory), revision + '\n', { mode: 0o444, flag: 'wx' })
}
