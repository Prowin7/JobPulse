const states = ['Saved','Applied','Skipped','Interview','Rejected']
const reasons = ['Wrong stack','Location','Experience','Other']
const ok = () => new Response('ok')
const schema = `CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, drafts TEXT, status TEXT DEFAULT '', reason TEXT DEFAULT '',
  pdf TEXT, pending INTEGER DEFAULT 0, touched INTEGER DEFAULT (unixepoch()))`

async function sync(db, body) {
  if (body.init) await db.prepare(schema).run()
  if (body.rows?.length) {
    await db.batch(body.rows.map(([id,drafts,status,reason]) =>
      db.prepare(`INSERT INTO jobs(id,drafts,status,reason) VALUES(?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET drafts=excluded.drafts`)
        .bind(id,JSON.stringify(drafts),status,reason)))
  }
  if (body.done) await db.prepare('UPDATE jobs SET pending=0,pdf=? WHERE id=?')
    .bind(body.pdf || null,body.done).run()
  if (!body.pull) return Response.json({})
  await db.prepare("DELETE FROM jobs WHERE status='' AND pending=0 AND touched<unixepoch()-2592000").run()
  return Response.json((await db.prepare(
    "SELECT id,status,reason,pending FROM jobs WHERE status!='' OR pending=1").all()).results)
}

async function handle(env, update) {
  const db = env.DB, chat = env.CHAT
  const q = update.callback_query, msg = q ? q.message : update.message
  if (String(msg?.chat?.id)!==chat || String((q || msg)?.from?.id)!==chat) return
  async function api(method, payload) {
    const res = await fetch('https://api.telegram.org/bot'+env.TOKEN+'/'+method,{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)
    })
    const result = await res.json()
    if (!result.ok && !result.description?.includes('message is not modified')) throw Error('Telegram')
  }
  const send = (text,reply_markup) => api('sendMessage',{chat_id:chat,text,reply_markup,disable_web_page_preview:true})
  const button = (label,id,active) => ({text:(active?'✓ ':'')+label,callback_data:label+':'+id})
  if (!q) {
    if (msg.text?.split('@')[0]==='/stats') {
      const rows = (await db.prepare("SELECT status,count(*) AS n FROM jobs WHERE status!='' GROUP BY status ORDER BY status").all()).results
      return send(rows.map(r=>r.status+' '+r.n).join(' · ') || 'No tracked applications yet.')
    }
    const links = [...(msg.entities||[]),...(msg.caption_entities||[])].map(e=>e.url)
    links.push(...((msg.text||msg.caption||'').match(/https:\/\/[^\s<>"\]]+/g)||[]))
    let count=0
    for (const link of links) {
      const li = /^https:\/\/(?:[a-z]+\.)?linkedin\.com\/(?:comm\/)?jobs\/view\/(?:[\w-]+-)?(\d{6,})(?:[/?#]|$)/i.exec(link)
      const nk = /^https:\/\/(?:www\.)?naukri\.com\/(job-listings-[a-z0-9-]+-\d{8,})(?:[/?#]|$)/i.exec(link)
      if (!li && !nk) continue
      const url = li ? 'https://www.linkedin.com/jobs/view/'+li[1] : 'https://www.naukri.com/'+nk[1]
      const hash = await crypto.subtle.digest('SHA-256',new TextEncoder().encode('manual:'+url))
      const id = Array.from(new Uint8Array(hash).slice(0,12),b=>b.toString(16).padStart(2,'0')).join('')
      if (await db.prepare('SELECT id FROM jobs WHERE id=?').bind(id).first()) continue
      await send('Private bookmark · verify India and experience\n'+url,{inline_keyboard:[
        [{text:'Apply',url}],states.slice(0,3).map(s=>button(s,id)),states.slice(3).map(s=>button(s,id))]})
      await db.prepare('INSERT OR IGNORE INTO jobs(id) VALUES(?)').bind(id).run()
      if (++count===5) break
    }
    return
  }
  const [action,id] = (q.data||'').split(':')
  const ack = text=>api('answerCallbackQuery',{callback_query_id:q.id,text}).catch(()=>{})
  if (!/^[a-f0-9]{24}$/.test(id) || ![...states,...reasons,'Resume','Referral','Email'].includes(action))
    return ack('Unknown action')
  const row = await db.prepare('SELECT * FROM jobs WHERE id=?').bind(id).first()
  if (!row) return ack('Alert expired or still syncing. Try again shortly.')
  if (action==='Resume') {
    if (row.pdf) {
      await ack('Sending PDF')
      try { return await api('sendDocument',{chat_id:chat,document:row.pdf}) }
      catch { await send('Could not resend PDF. Queuing a new copy.') }
    } else await ack('PDF queued for the next job scan.')
    await db.prepare('UPDATE jobs SET pending=1,pdf=NULL WHERE id=?').bind(id).run()
    return
  }
  if (action==='Email'||action==='Referral') {
    await ack('Preparing draft')
    return send(JSON.parse(row.drafts||'{}')[action] || 'Draft unavailable for this listing.')
  }
  const reason = reasons.includes(action) ? action : ''
  const status = reason ? 'Skipped' : action
  await db.prepare('UPDATE jobs SET status=?,reason=?,touched=unixepoch() WHERE id=?').bind(status,reason,id).run()
  await ack(reason || status)
  const rows = (msg.reply_markup?.inline_keyboard||[])
    .filter(r=>!reasons.includes(r[0]?.callback_data?.split(':')[0]))
    .map(r=>r.map(b=>{const s=b.callback_data?.split(':')[0];return states.includes(s)?button(s,id,s===status):b}))
  if (!reason && status==='Skipped') rows.push(reasons.slice(0,2).map(s=>button(s,id)),reasons.slice(2).map(s=>button(s,id)))
  if (rows.length) await api('editMessageReplyMarkup',{chat_id:chat,message_id:msg.message_id,
    reply_markup:{inline_keyboard:rows}}).catch(()=>send('Recorded '+status+'. Could not update the button.'))
}

export default {
  async fetch(req, env) {
    if (req.method!=='POST') return new Response(null,{status:404})
    try {
      const path = new URL(req.url).pathname
      if (path==='/sync' && env.ADMIN && req.headers.get('Authorization')==='Bearer '+env.ADMIN)
        return await sync(env.DB,await req.json())
      if (path!=='/telegram/'+env.SIGNATURE || !env.SECRET ||
          req.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.SECRET)
        return new Response(null,{status:403})
      await handle(env,await req.json())
      return ok()
    } catch { return new Response(null,{status:503}) }
  }
}
