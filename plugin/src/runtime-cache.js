import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { lstat, mkdir, mkdtemp, readFile, realpath, rename, rm, writeFile } from 'node:fs/promises'
import { join, toNamespacedPath } from 'node:path'
import { fileURLToPath } from 'node:url'
import { pipeline } from 'node:stream/promises'
import { extract } from 'tar'

const complete = '.dsh-runtime-ready'

export async function resolveRuntime(profile) {
  const platform = `${process.platform}-${process.arch}`
  const bundled = new URL('../server/', import.meta.url)
  let directory = fileURLToPath(bundled)
  if (!await statIfPresent(new URL('platform.json', bundled))) {
    let manifest
    try { manifest = import.meta.resolve(`@starpickerr/dsh-fudan-elearning-${platform}/package.json`) }
    catch (cause) {
      throw new Error(`未安装与 ${platform} 匹配的插件组件。支持 Apple 芯片 Mac 和 Windows x64；请使用包含可选依赖的安装方式。`, { cause })
    }
    directory = await ensureRuntime(fileURLToPath(new URL('./', manifest)), profile, platform)
  }
  const { target } = JSON.parse(await readFile(join(directory, 'platform.json'), 'utf8'))
  if (target !== platform) throw new Error(`此安装包适用于 ${target}，请安装当前平台的版本。`)
  return {
    command: toNamespacedPath(join(directory, process.platform === 'win32' ? 'elearning-mcp.exe' : 'elearning-mcp')),
    cwd: toNamespacedPath(directory),
  }
}

async function statIfPresent(path) {
  try { return await lstat(path) } catch (error) {
    if (error.code !== 'ENOENT') throw error
  }
}

async function cacheRoot(profile) {
  // DSH selects the trusted Profile root; do not follow any symlink below it.
  let path = await realpath(profile)
  for (const part of ['alcor', 'elearning', 'cache']) {
    path = join(path, part)
    try { await mkdir(path, { mode: 0o700 }) } catch (error) {
      if (error.code !== 'EEXIST') throw error
    }
    if (!(await lstat(path)).isDirectory()) throw new Error('eLearning 缓存路径不能使用链接或普通文件。')
  }
  return path
}

async function checkContents(directory, target) {
  const platform = join(directory, 'platform.json')
  const binary = join(directory, target.startsWith('win32-') ? 'elearning-mcp.exe' : 'elearning-mcp')
  if (!(await lstat(platform)).isFile() || !(await lstat(binary)).isFile() ||
      !(await lstat(join(directory, 'browsers'))).isDirectory() ||
      JSON.parse(await readFile(platform, 'utf8')).target !== target) {
    throw new Error(`eLearning 离线组件不完整或与 ${target} 不匹配。`)
  }
}

async function isReady(directory, target, digest) {
  const stat = await statIfPresent(directory)
  if (!stat) return false
  const marker = join(directory, complete)
  if (!stat.isDirectory() || !(await statIfPresent(marker))?.isFile() || await readFile(marker, 'utf8') !== digest) {
    throw new Error('eLearning 离线缓存不完整，请移除损坏的组件缓存后重试。')
  }
  await checkContents(directory, target)
  return true
}

function safeEntry(path, entry) {
  const parts = path.replace(/\/$/, '').split('/')
  if (!['File', 'Directory'].includes(entry.type) || entry.linkpath || (entry.mode & 0o7000) || parts[0] === complete ||
      parts.some(part => !part || part === '.' || part === '..' || /[. ]$|[\\:<>"|?*\x00-\x1f]/.test(part) ||
        /^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(\.|$)/i.test(part))) {
    throw new Error('eLearning 离线归档含有不支持的条目。')
  }
  return true
}

/** A digest directory becomes visible only after all entries have been verified and closed. */
export async function ensureRuntime(packageDir, profileDir, target = `${process.platform}-${process.arch}`) {
  const manifest = JSON.parse(await readFile(join(packageDir, 'package.json'), 'utf8'))
  const digest = manifest.dshRuntime?.sha256
  if (typeof digest !== 'string' || !/^[0-9a-f]{64}$/.test(digest)) throw new Error('eLearning 离线组件缺少有效指纹。')
  const cache = await cacheRoot(profileDir)
  const directory = join(cache, digest)
  if (await isReady(directory, target, digest)) return directory
  const stage = await mkdtemp(join(cache, '.extract-'))
  try {
    const hash = createHash('sha256')
    let totalSize = 0
    await pipeline(createReadStream(join(packageDir, 'server.tar.gz')), async function* (chunks) {
      for await (const chunk of chunks) {
        hash.update(chunk)
        yield chunk
      }
    }, input => extract({
      input, cwd: stage, strict: true, preserveOwner: false,
      filter(path, entry) {
        // The complete runtimes are below 450 MiB. Bound writes before trusting the archive digest.
        totalSize += entry.size
        if (totalSize > 1024 ** 3) throw new Error('eLearning 离线归档解包体积异常。')
        return safeEntry(path, entry)
      },
    }))
    if (hash.digest('hex') !== digest) throw new Error('eLearning 离线归档校验失败，请重新安装插件。')
    await checkContents(stage, target)
    await writeFile(join(stage, complete), digest, { flag: 'wx', mode: 0o600 })
    try { await rename(stage, directory) } catch (error) {
      // Another DSH process may have finished the same archive first.
      if (!await isReady(directory, target, digest)) throw error
    }
    return directory
  } finally {
    await rm(stage, { recursive: true, force: true })
  }
}
