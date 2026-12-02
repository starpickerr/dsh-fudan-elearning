import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { createReadStream, existsSync } from 'node:fs'
import { copyFile, cp, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { create as createTar } from 'tar'

const directory = import.meta.dirname
const repo = join(directory, '..')
const source = JSON.parse(await readFile(join(directory, 'source-lock.json'), 'utf8'))
const manifest = JSON.parse(await readFile(join(directory, 'package.json'), 'utf8'))
const mode = process.argv[2]
if (mode && mode !== 'platform') throw new Error('Expected platform.')
const destination = resolve(process.argv[3] ?? directory)
const target = `${process.platform}-${process.arch}`
if (!['darwin-arm64', 'win32-x64'].includes(target)) {
  throw new Error(`Build the plugin on macOS Apple Silicon or Windows x64 (current: ${target}).`)
}
const files = ['mcp_server.py', 'pyproject.toml', ...(await readdir(join(repo, source.module)))
  .filter(name => /\.(py|json|sql)$/.test(name)).map(name => source.module + '/' + name)].sort()
const sha256 = data => createHash('sha256').update(data).digest('hex')
const identity = (await Promise.all(files.map(async name => {
  const content = await readFile(join(repo, name), 'utf8')
  return name + '\0' + sha256(content.replace(/\r\n/g, '\n')) + '\n'
}))).join('')
if (sha256(identity) !== source.sourceSha256) throw new Error('The service sources differ from plugin/source-lock.json.')
const executable = process.platform === 'win32' ? 'python.exe' : 'python'
const venvPython = join(repo, '.venv', process.platform === 'win32' ? 'Scripts' : 'bin', executable)
const condaPython = process.env.CONDA_PREFIX && join(process.env.CONDA_PREFIX,
  ...(process.platform === 'win32' ? [executable] : ['bin', executable]))
const python = process.env.DSH_SOURCE_PYTHON || condaPython || (existsSync(venvPython) ? venvPython : executable)
const metadata = JSON.parse(execFileSync(python, ['-B', '-c', `
import importlib.metadata as metadata, json, sys, sysconfig
from pathlib import Path
locations = [Path(sysconfig.get_path('stdlib')), Path(sys.base_prefix), Path(sys.prefix)]
licenses = (p / name for p in locations for name in ('LICENSE.txt', 'LICENSE_PYTHON.txt'))
license_path = next((path for path in licenses if path.is_file()), None)
if license_path is None:
    raise SystemExit('Cannot find the Python runtime license.')
versions = {name: metadata.version(name) for name in ${JSON.stringify(Object.keys(source.dependencies))}}
print(json.dumps({'versions': versions, 'license': str(license_path)}))
`], { encoding: 'utf8' }))
for (const [name, version] of Object.entries(source.dependencies)) {
  if (metadata.versions[name] !== version) throw new Error(`Expected ${name} ${version}, found ${metadata.versions[name]}.`)
}
const stage = await mkdtemp(join(tmpdir(), 'dsh-source-package-'))
try {
  execFileSync(python, ['-B', join(repo, 'build_mcp.py'), '--dist-dir', stage, '--build-dir', join(stage, 'build')], { stdio: 'inherit' })
  const output = mode ? join(stage, 'package') : directory
  const server = mode ? join(stage, 'platform-server') : join(output, 'server')
  await rm(server, { recursive: true, force: true })
  if (process.platform === 'win32') {
    // The one-file bootloader extracts DLLs under TEMP, away from pnpm's nested install path.
    await mkdir(server, { recursive: true })
    const binary = source.binary + '.exe'
    await cp(join(stage, binary), join(server, binary))
  } else {
    // npm archives omit symlinks, including PyInstaller's linked runtime libraries.
    await cp(join(stage, source.binary), server, { recursive: true, dereference: true })
  }
  // A clean staging cache pins the shell to this driver, never to the packager's browser.
  const browsers = join(stage, 'browsers')
  execFileSync(python, ['-m', 'playwright', 'install', '--only-shell', 'chromium'], {
    stdio: 'inherit', env: { ...process.env, PLAYWRIGHT_BROWSERS_PATH: browsers },
  })
  const [shell] = (await readdir(browsers)).filter(name => /^chromium_headless_shell-\d+$/.test(name))
  if (!shell) throw new Error('Playwright did not install its Chromium headless shell.')
  await cp(join(browsers, shell), join(server, 'browsers', shell), { recursive: true })
  await writeFile(join(server, 'source.json'), JSON.stringify(source, null, 2) + '\n')
  await writeFile(join(server, 'platform.json'), JSON.stringify({ target }) + '\n')
  await mkdir(join(server, 'licenses'), { recursive: true })
  await cp(metadata.license, join(server, 'licenses/Python-LICENSE.txt'))
  if (mode !== 'platform') await import('./build-client.mjs')
  if (mode) {
    // The mirror limits npm's unpackedSize. Ship the complete offline runtime
    // as one compressed asset rather than charging that limit for every binary.
    await mkdir(output, { recursive: true })
    const archive = join(output, 'server.tar.gz')
    await createTar({
      cwd: server, file: archive, gzip: true, portable: true, noMtime: true,
      filter(name, stat) {
        if (!stat.isDirectory() && !stat.isFile()) throw new Error(`Unsupported runtime entry: ${name}`)
        return true
      },
    }, (await readdir(server)).sort())
    const hash = createHash('sha256')
    for await (const chunk of createReadStream(archive)) hash.update(chunk)
    const packed = {
      name: `${manifest.name}-${target}`, version: manifest.version,
      os: [process.platform], cpu: [process.arch], license: manifest.license,
      repository: manifest.repository, publishConfig: { access: 'public' },
      dshRuntime: { sha256: hash.digest('hex') },
    }
    for (const entry of ['THIRD_PARTY_NOTICES.md', 'DSH-LICENSE.txt']) {
      await cp(join(directory, entry), join(output, entry))
    }
    await writeFile(join(output, 'package.json'), JSON.stringify(packed, null, 2) + '\n')
    const result = execFileSync(process.execPath,
      [process.env.npm_execpath, 'pack', '--json', '--ignore-scripts', '--pack-destination', stage],
      { cwd: output, encoding: 'utf8' })
    const [{ filename, unpackedSize }] = JSON.parse(result)
    if (!Number.isSafeInteger(unpackedSize) || unpackedSize > 240 * 1024 * 1024) {
      throw new Error(`Platform package exceeds the 240 MiB release budget: ${unpackedSize} bytes`)
    }
    await mkdir(destination, { recursive: true })
    await copyFile(join(stage, filename), join(destination, filename))
    console.log(`${filename}: npm unpacked size ${unpackedSize} bytes`)
  }
} finally {
  await rm(stage, { recursive: true, force: true })
}
