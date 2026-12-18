import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { describe, it } from 'node:test'

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')

const readJson = (path: string) => JSON.parse(readFileSync(resolve(repoRoot, path), 'utf8'))

describe('Pi package configuration', () => {
  it('lets Ghostty paste text before forwarding image-only Cmd+V', () => {
    const config = readFileSync(resolve(repoRoot, 'dot-config/ghostty/config'), 'utf8')
    const pasteBindings = config.split('\n').filter((line) =>
      /^keybind\s*=\s*(?:[a-z]+:)*super\+v=/.test(line),
    )
    assert.deepEqual(pasteBindings, [
      'keybind = performable:super+v=paste_from_clipboard',
    ])
  })

  it('uses @tintinweb/pi-subagents without durable run records', () => {
    const settings = readJson('dot-pi/agent/settings.json')
    const subagents = readJson('dot-pi/agent/subagents.json')

    assert.ok(settings.packages.includes('npm:@tintinweb/pi-subagents'))
    assert.ok(!settings.packages.includes('npm:pi-subagents'))
    assert.equal(subagents.outputTranscript, false)
    assert.equal(subagents.schedulingEnabled, false)
  })

  it('requests Fast mode by default with a single Fast extension', () => {
    const settings = readJson('dot-pi/agent/settings.json')
    const fastPackages = settings.packages.filter((source: string) =>
      /^npm:(?:pi-fast|@diegopetrucci\/pi-(?:openai-fast|claude-fast|fast))(?:@|$)/.test(source),
    )

    assert.deepEqual(fastPackages, ['npm:pi-fast'])
    assert.equal(settings['pi-fast'].enabledByDefault, true)
    for (const file of ['openai-fast.json', 'fast.json']) {
      assert.equal(existsSync(resolve(repoRoot, 'dot-pi/agent/extensions', file)), false)
    }
  })

  it('launches Pi with in-memory task storage', () => {
    const result = spawnSync(
      'zsh',
      ['-f', '-c', 'compdef() { :; }; source ./zsh/60-ai.zsh; PI_BIN=/usr/bin/env; π'],
      {
        cwd: repoRoot,
        encoding: 'utf8',
        env: Object.fromEntries(Object.entries(process.env).filter(([key]) => key !== 'PI_TASKS')),
      },
    )

    assert.equal(result.status, 0, result.stderr)
    assert.match(result.stdout, /^PI_TASKS=off$/m)
  })
})
