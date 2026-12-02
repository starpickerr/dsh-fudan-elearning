import { execFileSync } from 'node:child_process'
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import './build-client.mjs'

const directory = import.meta.dirname
const manifest = JSON.parse(await readFile(join(directory, 'package.json'), 'utf8'))
const destination = resolve(process.argv[2] ?? directory)
// Resolving the platform packages before their first publication would break the build's npm ci.
delete manifest.private
delete manifest.scripts
delete manifest.devDependencies
manifest.files = manifest.files.filter(entry => entry !== 'server')
manifest.publishConfig = { access: 'public' }
manifest.optionalDependencies = Object.fromEntries(
  ['darwin-arm64', 'win32-x64'].map(target => [`${manifest.name}-${target}`, manifest.version]),
)
const stage = await mkdtemp(join(tmpdir(), 'dsh-public-plugin-'))
try {
  for (const entry of manifest.files) {
    const path = entry === 'locale/*.json' ? 'locale' : entry
    await cp(join(directory, path), join(stage, path), { recursive: true })
  }
  await writeFile(join(stage, 'package.json'), JSON.stringify(manifest, null, 2) + '\n')
  await mkdir(destination, { recursive: true })
  execFileSync(process.execPath, [process.env.npm_execpath, 'pack', '--ignore-scripts', '--pack-destination', destination],
    { cwd: stage, stdio: 'inherit' })
} finally {
  await rm(stage, { recursive: true, force: true })
}
