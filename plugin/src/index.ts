import {modeConfig,guardSource} from '../../../dsh-alcor-secretary/packages/dsh-alcor-plugin-information/src/host-policy.js'
import { registerBundledSkills } from '../../../dsh-alcor-secretary/packages/dsh-alcor-organizer/src/skills.js'
import { fileURLToPath } from 'node:url'
import { existsSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { join, toNamespacedPath } from 'node:path'
import { Service } from '@deepseek-ai/cordis'
import { Remote, TypertRemoteService } from '@deepseek-ai/dsh-typert-protocol'
import { dshHomePath } from '@deepseek-ai/dsh-home-paths'
import Elearning, { checkConnection } from './elearning.js'
import { remote, schemas } from './remote.js'
import { ensureRuntime } from './runtime-cache.js'
import { initializeProfile } from '../../../dsh-alcor-secretary/packages/dsh-alcor-organizer/src/profile-migration.js'

class SchoolRemote extends TypertRemoteService {
  static inject = ['typert', 'alcorElearning']
  constructor(ctx) { super(ctx, 'alcorSchool', { namespace: 'alcorSchool' }) }
  async [Service.init]() { this.ctx.typert.register({ package: '@alcor/elearning', face: 'host', schemas: [], invocations: remote.descriptors, model: { services: [], events: [], objects: [] } }) }
  private checkOwner() {
    const call = this.ctx.invocation
    if (call?.peer?.principal?.kind !== 'owner' || call.signal.aborted || call.peer.signal.aborted) throw new Error('请在本机插件设置中管理 eLearning 账号。')
  }
  @Remote elearningAccount(request) { this.checkOwner(); schemas.elearningAccount[0].parse(request); return this.ctx.alcorElearning.state({ includeUsername: true }) }
  @Remote saveElearningAccount(request) { this.checkOwner(); return this.ctx.alcorElearning.save(schemas.saveElearningAccount[0].parse(request)) }
  @Remote removeElearningAccount(request) { this.checkOwner(); schemas.removeElearningAccount[0].parse(request); return this.ctx.alcorElearning.remove() }
  @Remote checkElearning(request) { this.checkOwner(); schemas.checkElearning[0].parse(request); return checkConnection(this.ctx) }
}

export const inject = ['credentials', 'authorization', 'tools', 'typert']
export const Config=modeConfig('both')
export async function apply(ctx, config) {
  const selected = ctx.get('profileContext')?.startedBundles
  if (!Array.isArray(selected)) throw new Error('无法确认当前 Profile 的插件，已停止 Alcor 启动。')
  if (selected.includes('@stella/elearning') || selected.includes('@alcor/elearning')) throw new Error('新旧插件不能同时启用，请先在此 Profile 停用旧包。')
  await initializeProfile(ctx)
  const profile = ctx.get('profileContext')?.dir ?? dshHomePath('profiles', 'default')
  const platform = `${process.platform}-${process.arch}`
  const bundled = new URL('../server/', import.meta.url)
  let directory = fileURLToPath(bundled)
  if (!existsSync(new URL('platform.json', bundled))) {
    let manifest
    try {
      manifest = import.meta.resolve(`@starpickerr/dsh-fudan-elearning-${platform}/package.json`)
    } catch (cause) {
      throw new Error(`未安装与 ${platform} 匹配的插件组件。支持 Apple 芯片 Mac 和 Windows x64；请使用包含可选依赖的安装方式。`, { cause })
    }
    directory = await ensureRuntime(fileURLToPath(new URL('./', manifest)), profile, platform)
  }
  const { target } = JSON.parse(await readFile(join(directory, 'platform.json'), 'utf8'))
  if (target !== platform) throw new Error(`此安装包适用于 ${target}，请安装当前平台的版本。`)
  const command = toNamespacedPath(join(directory, process.platform === 'win32' ? 'elearning-mcp.exe' : 'elearning-mcp'))
  const cwd = toNamespacedPath(directory)
  registerBundledSkills(ctx, 'alcor-elearning', new URL('../skills/', import.meta.url))
  guardSource(ctx,config,'mcp__elearning__')
  if (ctx.get('alcorElearning')) ctx.logger.warn('沿用已有的 eLearning 连接；如需使用随包服务，请停用旧配置后重启。')
  else await ctx.plugin(Elearning, { command, cwd, dataDir: join(profile, 'alcor', 'elearning'), args: [] }).await()
  await ctx.plugin(SchoolRemote).await()
}
