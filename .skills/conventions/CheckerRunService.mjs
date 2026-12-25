#!/usr/bin/env node
// Runs the conventions checker, kept in TaylorURL/.github under ship/services/conventions/, as main has it now.
// Usage: node CheckerRunService.mjs [repo] [--changed <ref>] [--record run|gate] [--json] [--todo [--run <run folder>] | --log <run folder> | --miss <rule> <path> <why> | --rule <rule> wording|meaning]
//   ConventionsCheckService.mjs there says what each option and conventions.json setting does.
//   --record writes stats.json beside this file. Offline, the newest copy already fetched runs, and stderr says so.
// Exit code: 0 when the count is 0, 1 when it isn't, 2 when it has no source folder to check, 3 when there is no checker to run,
//   4 when a rule of the standard changed and nobody has said how.
import { execFileSync, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, renameSync, rmSync, statSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const REPO = 'https://github.com/TaylorURL/.github.git'
const CHECKER = 'ship/services/conventions/ConventionsCheckService.mjs'
const DAY = 24 * 60 * 60 * 1000
const copies = join(homedir(), '.cache', 'conventions-checker')
mkdirSync(copies, { recursive: true })

// The repo is public, so no sign-in is sent and none is asked for.
const git = (...args) =>
  execFileSync('git', ['-c', 'credential.helper=', ...args], {
    encoding: 'utf8', timeout: 30000, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, GIT_TERMINAL_PROMPT: '0' },
  })
const age = (name) => Date.now() - statSync(join(copies, name)).mtimeMs
const ready = () => readdirSync(copies).filter((n) => existsSync(join(copies, n, CHECKER)) && /^[0-9a-f]{40}$/.test(n)).sort((a, b) => age(a) - age(b))

let commit
try {
  commit = git('ls-remote', REPO, 'refs/heads/main').split(/\s/)[0]
  if (!existsSync(join(copies, commit, CHECKER))) {
    const fresh = mkdtempSync(join(copies, 'new-'))
    git('clone', '--quiet', '--depth=1', REPO, fresh)
    commit = git('-C', fresh, 'rev-parse', 'HEAD').trim()
    // Another run may have put the same copy in place first; either one serves.
    if (existsSync(join(copies, commit))) rmSync(fresh, { recursive: true, force: true })
    else renameSync(fresh, join(copies, commit))
    for (const old of readdirSync(copies)) if (old !== commit && age(old) > DAY) rmSync(join(copies, old), { recursive: true, force: true })
  }
} catch (e) {
  commit = ready()[0]
  if (!commit) {
    console.error(`the conventions checker could not be fetched and no copy is here: ${e.message.split('\n')[0]}`)
    process.exit(3)
  }
  console.error(`GitHub could not be reached, so this count used the checker at ${commit.slice(0, 7)}, which may be old`)
}

const stats = join(dirname(fileURLToPath(import.meta.url)), 'stats.json')
const run = spawnSync(process.execPath, [join(copies, commit, CHECKER), ...process.argv.slice(2), '--stats', stats], { stdio: 'inherit' })
process.exit(run.status ?? 3)
