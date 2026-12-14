import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync,rmSync,writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
test('Dev accepts only local assignment simulation, including when reads are enabled', async t=>{
  process.env.ALCOR_DEV="1"
  const home=process.env.DSH_HOME=mkdtempSync(join(tmpdir(),'dsh-dev-'))
  t.after(()=>rmSync(home,{recursive:true,force:true}))
  const { schoolDenied,simulateSubmission } = await import('../plugin/src/dev-school.js')
  const denied=name=>schoolDenied('mcp__elearning__'+name)
  assert.ok(denied('list_courses'))
  for (const school of ['read','scope','mock']) {
    writeFileSync(join(home,'alcor-dev.json'),JSON.stringify({school,sending:true}))
    assert.equal(!denied('get_assignment'),school==='read')
    assert.ok(denied('submit_assignment'))
    assert.ok(denied('unknown'))
    assert.equal(simulateSubmission(0).simulated,true)
  }
})
