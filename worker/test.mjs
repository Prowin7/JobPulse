import {test} from 'node:test'
import assert from 'node:assert/strict'
import {DatabaseSync} from 'node:sqlite'
import worker from './index.mjs'

test('private webhook, history, status, drafts, PDF and bookmarks',async t=>{
  const db = new DatabaseSync(':memory:')
  const DB = {batch:stmts=>stmts.map(s=>s.run()),prepare(sql){
    const stmt=db.prepare(sql)
    let args=[]
    return {bind(...values){args=values;return this},run:()=>stmt.run(...args),
      first:()=>stmt.get(...args),all:()=>({results:stmt.all(...args)})}
  }}
  const env={DB,CHAT:'42',ADMIN:'admin',SECRET:'secret',SIGNATURE:'signed',TOKEN:'fake'}
  const calls=[]
  t.mock.method(globalThis,'fetch',async (url,opts)=>{
    calls.push([url.split('/').pop(),JSON.parse(opts.body)])
    return Response.json({ok:true})
  })
  const req=(path,body,headers)=>worker.fetch(new Request('https://example.org/'+path,
    {method:'POST',body:JSON.stringify(body),headers}),env)
  const sync=async body=>(await req('sync',body,{Authorization:'Bearer admin'})).json()
  const post=async body=>assert.equal((await req('telegram/signed',body,
    {'X-Telegram-Bot-Api-Secret-Token':'secret'})).status,200)
  const id='a'.repeat(24)
  const message={chat:{id:42},from:{id:42},message_id:123,
    reply_markup:{inline_keyboard:[[{text:'Applied',callback_data:'Applied:'+id}]]}}
  const tap=(action,user=42)=>post({callback_query:{message,from:{id:user},id:'q',data:action+':'+id}})
  assert.equal((await req('sync',{},{})).status,403)
  assert.equal((await req('telegram/signed',{},{})).status,403)
  const rows=[[id,{Email:'mail',Referral:'intro'},'','']]
  await sync({init:true,rows})
  await tap('Applied',11)
  assert.equal(calls.length,0)
  for(const state of ['Saved','Applied','Interview','Rejected','Skipped']) {
    await tap(state)
    assert.equal(calls.at(-1)[0],'editMessageReplyMarkup')
    assert.equal((await sync({pull:true}))[0].status,state)
  }
  await tap('Wrong stack')
  await sync({rows})
  assert.equal((await sync({pull:true}))[0].reason,'Wrong stack')
  await post({message:{...message,text:'/stats'}})
  assert.equal(calls.at(-1)[1].text,'Skipped 1')
  await tap('Email')
  assert.equal(calls.at(-1)[1].text,'mail')
  await tap('Referral')
  assert.equal(calls.at(-1)[1].text,'intro')
  await tap('Resume')
  assert.equal((await sync({pull:true}))[0].pending,1)
  await sync({done:id,pdf:'doc'})
  await tap('Resume')
  assert.equal(calls.at(-1)[1].document,'doc')
  await post({message:{...message,text:'https://linkedin.com/jobs/view/1234567?x=1'}})
  assert.equal(calls.at(-1)[1].reply_markup.inline_keyboard[0][0].url,'https://www.linkedin.com/jobs/view/1234567')
})
