#!/usr/bin/env node
// Returns the moment every worker's done file exists. Never waits a set time.
// Usage: node DoneFileWaitService.mjs <done file> [<done file> ...]
// Exit code: 0 when all exist; 1 if the cap passes first, with the missing ones listed.
import { existsSync } from 'node:fs'

const files = process.argv.slice(2)
if (!files.length) {
  console.log('give at least one done file')
  process.exit(2)
}
const CAP_MS = 570_000 // just under the longest a foreground command may run; a backstop for a dead worker, not a wait
const start = performance.now()
const seen = new Set()

const tick = () => {
  for (const f of files) {
    if (!seen.has(f) && existsSync(f)) {
      seen.add(f)
      console.log(`done after ${Math.round((performance.now() - start) / 1000)}s: ${f}`)
    }
  }
  if (seen.size === files.length) process.exit(0)
  if (performance.now() - start > CAP_MS) {
    for (const f of files) if (!seen.has(f)) console.log(`NOT DONE: ${f}`)
    console.log('Check each worker that is not done: if it is still working, run this again; if it stopped, start a new one.')
    process.exit(1)
  }
}
tick()
setInterval(tick, 250)
