import { readFile, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { build } from 'esbuild'

const directory = import.meta.dirname
const repo = join(directory, '..')
const manifest = JSON.parse(await readFile(join(directory, 'package.json'), 'utf8'))
const alcor = process.env.ALCOR_SOURCE ? resolve(process.env.ALCOR_SOURCE) : resolve(repo, '../dsh-alcor-secretary')
const sharedSources = {
  name: 'alcor-shared-sources',
  setup(build) {
    build.onResolve({ filter: /^\.\.\/\.\.\/\.\.\/dsh-alcor-secretary\// }, ({ path }) => ({
      path: join(alcor, path.slice('../../../dsh-alcor-secretary/'.length)),
    }))
  },
}
await build({ entryPoints: [join(directory, 'src/index.ts')], outdir: join(directory, 'lib'), bundle: true,
  plugins: [sharedSources], packages: 'external', format: 'esm', platform: 'node', target: 'node24' })
const client = await build({ entryPoints: [join(directory, 'src/client.jsx')], bundle: true,
  external: ['react', 'react-dom', 'zod', '@deepseek-ai/cordis', '@deepseek-ai/dsh-client-ui-primitives'],
  plugins: [sharedSources], loader: { '.css': 'text', '.svg': 'dataurl' }, format: 'cjs', platform: 'browser', write: false, target: 'es2022' })
await writeFile(join(directory, 'lib/client.js'), `window.__ModuleLoader__.load({id:${JSON.stringify(manifest.name)},factory(require){const module={exports:{}};const exports=module.exports;\n${client.outputFiles[0].text}\nreturn module.exports;}});\n`)
