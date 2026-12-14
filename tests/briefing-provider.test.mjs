import assert from 'node:assert/strict'
import test from 'node:test'
import {briefingProvider} from '../plugin/src/briefing-provider.js'
const service = {generation:1,briefingSource:async()=>({accountId:'A',arguments:{course_ids:['2']}}),
  courseOptions:async()=>[{id:'2',name:'Course'},{id:'3',name:'Not authorized'}]}
const args = {source_id:'courses',account_id:'A',offset:0,limit:100,until:'2026-11-12T09:00:00Z',filters:{resource_types:['grade']}}
const signal = AbortSignal.timeout(20000)
test('directory defaults, scope enforcement and zero grade',async()=>{
  const provider = briefingProvider({...service,ctx:{tools:{execute:async({calls:[call]})=>{
    const options=JSON.parse(call.arguments)
    assert.equal(options.limit,50)
    assert.deepEqual(options.course_ids,['2'])
    assert.deepEqual(options.resource_types,['grade'])
    return {results:[{result:{value:{next_offset:null,source_items:[{source_id:'2:grade:1',payload:{course_id:'2',resource_type:'grade',submission_status:'graded',score:0}}]}}}]}
  }}}})
  const {sources:[row]} = await provider.sources({legacy_policy:{course_grade:'exclude'}})
  assert.deepEqual(row.defaults.course_ids,['2'])
  assert.equal(row.defaults.resource_types.includes('course_grade'),false)
  assert.deepEqual(row.filters[0].options,[])
  const {sources:[expanded]} = await provider.sources({include_options:true,account_id:'A'})
  assert.equal(expanded.filters[0].options.length,1)
  await assert.rejects(provider.fetch({...args,filters:{course_ids:['3']}},signal),/范围/)
  await assert.rejects(provider.fetch({...args,account_id:'B'},signal),/账号/)
  const page=await provider.fetch(args,signal)
  assert.match(page.items[0].payload.briefing_decision.summary,/0/)
  assert.equal(page.items[0].payload.entity_id,'2:assignment:1')
})
test('revocation during page read cannot yield any items', async()=>{
  const active = {...service,ctx:{tools:{execute:async()=>{
    active.generation++
    return {results:[{result:{value:{next_offset:null,source_items:[]}}}]}
  }}}}
  await assert.rejects(briefingProvider(active).fetch(args,signal),/连接已变化/)
})
