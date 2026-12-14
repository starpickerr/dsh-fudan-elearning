// Isolated smoke test, using the official DSH Host and the actual packed pair.
// No school identity, personal profile, or network login is required.
import assert from 'node:assert/strict'
import {spawn} from 'node:child_process'
import {randomUUID} from 'node:crypto'
import {once} from 'node:events'
import {mkdir,mkdtemp,readFile,rm,writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join,resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {setTimeout as delay} from 'node:timers/promises'

const [command,...args] = process.argv.slice(2)
const plugin=resolve(import.meta.dirname,'../plugin')
const {name,version,engines}=JSON.parse(await readFile(join(plugin,'package.json')))
const platform=process.platform+'-'+process.arch
const archive=suffix=>pathToFileURL(join(plugin,name.slice(1).replace('/','-')+suffix+'-'+version+'.tgz')).href
const home=await mkdtemp(join(tmpdir(),'school-host-'))
const profile=join(home,'.dsh','profiles','web')
const env={...process.env,HOME:home,USERPROFILE:home,DSH_HOME:join(home,'.dsh'),DSH_TELEMETRY_DISABLED:'1',
  XDG_CONFIG_HOME:join(home,'config'),XDG_DATA_HOME:join(home,'data'),XDG_CACHE_HOME:join(home,'cache')}
delete env.ALCOR_ELEARNING_CREDENTIAL
delete env.ALCOR_DEV
for(const key of Object.keys(env))if(/(?:npm_token|node_auth_token|github_token)/i.test(key))delete env[key]

async function smoke(command,args){
  const child=spawn(command,[...args,'--profile','web','--no-open','--host','127.0.0.1','--port','0'],
    {cwd:home,env,stdio:['ignore','pipe','pipe']})
  let output=''
  const collect=chunk=>{output=(output+chunk).slice(-6000)}
  child.stdout.on('data',collect)
  child.stderr.on('data',collect)
  try {
    let url
    for(let i=0;i<600&&!url&&child.exitCode===null;i++){
      await delay(100)
      url=output.match(/http:\/\/127\.0\.0\.1:\d+\/\?token=[A-Za-z0-9._~-]+/)?.[0]
    }
    assert(url,'Host failed to start')
    const entry=await fetch(url,{redirect:'manual'})
    const cookie=entry.headers.get('set-cookie')?.split(';')[0]
    assert(cookie)
    const origin=new URL(url).origin
    const method='alcorSchool/elearningAccount'
    const response=await fetch(origin+'/api/'+method,{method:'POST',
      headers:{Origin:origin,Cookie:cookie,'content-type':'application/json'},
      body:JSON.stringify({type:'client-request',rpcId:randomUUID(),method,payload:{args:{request:{}}}})})
    const {result}=await response.json()
    assert.equal(result?.ok,true,result?.error?.code)
    assert.equal(result.value.installed,true)
    assert.equal(result.value.configured,false)
    assert.equal(result.value.connected,false)
  } catch(error) {
    console.error(output.replace(/([?&]token=)[^\s&]+/g,'$1[redacted]').slice(-2000))
    throw error
  } finally {
    if(child.exitCode===null){
      const ended=once(child,'exit')
      child.kill()
      const timer=setTimeout(()=>child.kill('SIGKILL'),8000)
      try {await ended} finally {clearTimeout(timer)}
    }
  }
}

try {
  await mkdir(profile,{recursive:true})
  await writeFile(join(profile,'cordis.yml'),'[]\n')
  await writeFile(join(profile,'package.json'),JSON.stringify({
    private:true,name:'school-host-test',dsh:{profile:{bundles:['@deepseek-ai/dsh-base','@deepseek-ai/dsh-web-app',name]}},
    dependencies:{[name]:archive('')},overrides:{[name+'-'+platform]:archive('-'+platform)}
  }))
  const npm=process.env.npm_execpath
  assert(npm,'Run with npm run test:host')
  const install=spawn(process.execPath,[npm,'install','--legacy-peer-deps','--ignore-scripts','--no-audit','--no-fund'],{cwd:profile,env,stdio:'inherit'})
  assert.equal((await once(install,'exit'))[0],0)
  for(const key of [name,name+'-'+platform]){
    assert.equal(JSON.parse(await readFile(join(profile,'node_modules',key,'package.json'))).version,version)
  }
  async function verify(executable,params,label){
    await smoke(executable,params)
    await smoke(executable,params)
    console.log('Official Host: installed, account RPC and restart verified',label,version,platform)
  }
  if(command) await verify(command,args,'local')
  else for(const release of (process.env.TEST_DSH_VERSION ? [process.env.TEST_DSH_VERSION] : engines.dsh.split(' || '))){
    assert(engines.dsh.split(' || ').includes(release))
    console.log('Installing DSH', release)
    assert.match(release,/^\d+\.\d+\.\d+(?:-[a-z]+\.\d+)?$/)
    const dir=join(home,'host-'+release)
    await mkdir(dir)
    await writeFile(join(dir,'package.json'),'{"private":true}')
    const installer=spawn(process.execPath,[npm,'install','--ignore-scripts','--no-audit','--no-fund','--prefer-offline','--fetch-retries=2','--loglevel=http',
      '@deepseek-ai/dsh@'+release],{cwd:dir,env,stdio:'inherit'})
    assert.equal((await once(installer,'exit'))[0],0)
    const host=join(dir,'node_modules','@deepseek-ai','dsh')
    assert.equal(JSON.parse(await readFile(join(host,'package.json'))).version,release)
    await verify(process.execPath,['--expose-internals',join(host,'lib','bin.js')],release)
  }
} finally {await rm(home,{recursive:true,force:true,maxRetries:3})}
