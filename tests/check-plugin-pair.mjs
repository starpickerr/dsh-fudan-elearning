// Exercise an npm install before publication without installing the runtime as a direct dependency.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { ensureRuntime } from '../plugin/src/runtime-cache.js'

const plugin = resolve(import.meta.dirname, '../plugin')
const { name, version } = JSON.parse(await readFile(join(plugin, 'package.json')))
const target = process.platform + '-' + process.arch
const other = target === 'win32-x64' ? 'darwin-arm64' : 'win32-x64'
const archive = suffix => join(plugin, name.slice(1).replace('/', '-') + suffix + '-' + version + '.tgz')
const temporary = await mkdtemp(join(tmpdir(), 'npm-plugin-install-'))
const npm = (cwd, ...args) => execFileSync(process.execPath, [process.env.npm_execpath, ...args], { cwd, stdio: 'inherit' })
try {
  const foreign = join(temporary, 'foreign')
  await mkdir(foreign)
  const [os, cpu] = other.split('-')
  await writeFile(join(foreign, 'package.json'), JSON.stringify({ name: name + '-' + other, version, os: [os], cpu: [cpu] }))
  npm(foreign, 'pack', '--ignore-scripts', '--pack-destination', temporary)
  await writeFile(join(temporary, 'package.json'), JSON.stringify({
    private: true, dependencies: { [name]: 'file:' + archive('') }, overrides: {
      [name + '-' + target]: 'file:' + archive('-' + target),
      [name + '-' + other]: 'file:' + join(temporary, name.slice(1).replace('/', '-') + '-' + other + '-' + version + '.tgz'),
    },
  }))
  npm(temporary, 'install', '--ignore-scripts', '--no-fund', '--no-audit', '--legacy-peer-deps')
  const wrapper = join(temporary, 'node_modules', name)
  const manifest = JSON.parse(await readFile(join(wrapper, 'package.json')))
  assert.deepEqual(manifest.optionalDependencies, { [name + '-' + target]: version, [name + '-' + other]: version })
  assert(!manifest.private && manifest.dsh.bundle && !existsSync(join(wrapper, 'server')))
  assert(!existsSync(wrapper + '-' + other))
  // npm's unpackedSize is what the mirror limits, not the size of the outer .tgz.
  for (const file of [archive(''), archive('-' + target)]) {
    const output = execFileSync(process.execPath,
      [process.env.npm_execpath, 'pack', '--dry-run', '--ignore-scripts', '--json', file], { cwd: temporary })
    const [packed] = JSON.parse(output)
    assert(packed.unpackedSize <= 240 * 1024 ** 2, `${packed.id}: ${packed.unpackedSize} exceeds 240 MiB`)
  }
  const component = wrapper + '-' + target
  assert(!existsSync(join(component, 'server')), 'The platform package must not also ship the loose runtime')
  const server = await ensureRuntime(component, temporary, target)
  assert.equal(JSON.parse(await readFile(join(server, 'platform.json'))).target, target)
  const source = JSON.parse(await readFile(join(server, 'source.json')))
  assert.deepEqual(source, JSON.parse(await readFile(join(plugin, 'source-lock.json'))))
  const venv = resolve(plugin, '../.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const python = process.env.DSH_SOURCE_PYTHON || (existsSync(venv) ? venv : 'python')
  execFileSync(python, [join(import.meta.dirname, 'check_packaged_browser.py'), server], { stdio: 'inherit' })
} finally {
  await rm(temporary, { recursive: true, force: true })
}
