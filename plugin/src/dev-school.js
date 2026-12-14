import { readFileSync } from 'node:fs'
import { join } from 'node:path'
const home = process.env.DSH_HOME ?? ''
const dev = process.env.ALCOR_DEV !== undefined || /(^|[/\\])DSH-Dev([/\\]|$)/i.test(home)
export function schoolMode() {
  if (!dev) return 'daily'
  try {
    if (JSON.parse(readFileSync(join(home,'alcor-dev.json'),'utf8')).school === 'read') return 'read'
  } catch { /* Default to offline. */ }
  return 'mock'
}
export function schoolDenied(name) {
  if (!name.startsWith('mcp__elearning__')) return
  const mode = schoolMode()
  if (mode === 'daily') return
  if (mode === 'read' && ['list_courses','fetch','list_files','get_assignment','download_file'].includes(name.slice('mcp__elearning__'.length))) return
  return 'Dev 不会提交真实作业或访问未启用的学校服务。'
}

export const course = {id:'1001',name:'DEV · 软件工程'}
// Deliberately separate from submit_assignment: never accepts files, real IDs or credentials.
export function simulateSubmission(previous) {
  if (!dev) throw Error('仅限开发环境。')
  return {course:course.name,assignment:'DEV · 测试作业',attempt:previous+1,simulated:true}
}
