import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { lstat, mkdir, mkdtemp, readFile, readdir, realpath, rm, symlink, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { ensureRuntime } from '../plugin/src/runtime-cache.js'

const { create } = createRequire(new URL('../plugin/package.json', import.meta.url))('tar')
const target = process.platform + '-' + process.arch
const binary = process.platform === 'win32' ? 'elearning-mcp.exe' : 'elearning-mcp'

async function fixture(t) {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'elearning-runtime-')))
  t.after(() => rm(root, { recursive: true, force: true }))
  const source = join(root, 'source'), profile = join(root, 'profile'), pkg = join(root, 'pkg')
  for (const dir of [source, profile, pkg]) await mkdir(dir)
  await writeFile(join(source, 'platform.json'), JSON.stringify({ target }))
  await writeFile(join(source, binary), 'offline service', { mode: 0o755 })
  await mkdir(join(source, 'browsers'))
  await writeFile(join(source, 'browsers', 'fixture'), 'offline browser')
  const file = join(pkg, 'server.tar.gz')
  async function pack(options = {}) {
    await create({ cwd: source, file, gzip: true, portable: true, ...options }, await readdir(source))
    const digest = createHash('sha256').update(await readFile(file)).digest('hex')
    await writeFile(join(pkg, 'package.json'), JSON.stringify({ dshRuntime: { sha256: digest } }))
    return digest
  }
  return { source, profile, pkg, file, pack, cache: join(profile, 'alcor', 'elearning', 'cache') }
}

test('concurrent cold starts publish one complete runtime; warm starts do not unpack', async t => {
  const f = await fixture(t), digest = await f.pack()
  const results = await Promise.all(Array.from({length: 4}, () => ensureRuntime(f.pkg, f.profile)))
  assert.deepEqual([...new Set(results)], [join(f.cache, digest)])
  assert.deepEqual(await readdir(f.cache), [digest])
  assert.equal(await readFile(join(results[0], 'browsers', 'fixture'), 'utf8'), 'offline browser')
  if (process.platform !== 'win32') assert.ok((await lstat(join(results[0], binary))).mode & 0o100)
  await rm(f.file)
  const alias = join(f.pkg, 'profile-alias')
  await symlink(f.profile, alias, process.platform === 'win32' ? 'junction' : 'dir')
  assert.equal(await ensureRuntime(f.pkg, alias), results[0])
})

test('a damaged archive or wrong platform cannot publish a partial runtime; retry works', async t => {
  const f = await fixture(t)
  await f.pack()
  await writeFile(join(f.pkg, 'package.json'), JSON.stringify({ dshRuntime: { sha256: 'f'.repeat(64) } }))
  await assert.rejects(ensureRuntime(f.pkg, f.profile), /校验失败/)
  assert.deepEqual(await readdir(f.cache), [])
  const digest = await f.pack()
  await assert.rejects(ensureRuntime(f.pkg, f.profile, 'wrong-platform'), /不匹配|ENOENT/)
  assert.deepEqual(await readdir(f.cache), [])
  assert.equal(await ensureRuntime(f.pkg, f.profile), join(f.cache, digest))
})

test('a link in the cache ancestry is refused without writing through it', async t => {
  const f = await fixture(t)
  await f.pack()
  await symlink(f.source, join(f.profile, 'alcor'), process.platform === 'win32' ? 'junction' : 'dir')
  await assert.rejects(ensureRuntime(f.pkg, f.profile), /缓存路径/)
  assert.ok(!(await readdir(f.source)).includes('elearning'))
})

test('links inside the runtime archive are not unpacked', async t => {
  const f = await fixture(t)
  // A junction is available to unprivileged Windows test runners.
  await symlink(join(f.source, 'browsers'), join(f.source, 'other-browser'), process.platform === 'win32' ? 'junction' : 'dir')
  await f.pack()
  await assert.rejects(ensureRuntime(f.pkg, f.profile), /不支持的条目/)
  assert.deepEqual(await readdir(f.cache), [])
})

test('a reserved Windows device path is refused on every build host', async t => {
  const f = await fixture(t)
  await f.pack({ prefix: 'con' })
  await assert.rejects(ensureRuntime(f.pkg, f.profile), /不支持的条目/)
  assert.deepEqual(await readdir(f.cache), [])
})
