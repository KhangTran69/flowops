import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { writeRevision } from './build-revision.mjs'

const directory = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'dist')
writeRevision(directory, process.env.FLOWOPS_BUILD_REVISION || '')
