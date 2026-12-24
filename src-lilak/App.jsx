/**
 * mail — the reading screen (stage 2, read only): boxes and addresses on the left,
 * conversations in the middle, the open conversation on the right.
 *
 * A mail's HTML never touches this page: the backend strips it to plain markup and
 * hands back a whole page with a CSP that loads nothing, shown in a sandboxed frame
 * (no scripts, no same-origin). Images load only after the reader presses the button.
 */
import './strings.js'
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { tr } from 'lilak-ui/i18n.jsx'
import { Icon as KitIcon } from 'lilak-ui'
import { RackTable, RackRow, RackTabs, RackBar, BarIcon, FootFind, useFindKey, RackMenu, RackRail, MenuRow, useRackMenu, useEditorPanes, usePaneSplit, RackPaneStrip, RackPaneTools, paneLayout, paneStyles, FULL, PORTAL_BASE, authHeaders, brandStyle, useColumnWidths } from 'racklist'
import { useMenuGroups } from 'racklist/menu.jsx'
import { useTabSpread } from 'racklist/panes.jsx'
import { load as stored, save as store } from 'racklist/portal.js'
import { RackSkeleton } from 'racklist/table.jsx'

const BOXES = ['inbox', 'sent', 'drafts', 'all', 'trash', 'junk']

async function api(path, opts = {}) {
  const r = await fetch(`${PORTAL_BASE}/api/${path}`, { ...opts, headers: { ...authHeaders(), ...(opts.headers || {}) } })
  if (!r.ok) throw Object.assign(new Error(String(r.status)), { status: r.status })
  return r
}
const getJson = (path) => api(path).then((r) => r.json())
const send = (path, method, body) => api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then((r) => r.json())
const qs = (o) => Object.entries(o).filter(([, v]) => v !== '' && v != null).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&')
const pad = (n) => String(n).padStart(2, '0')
function when(iso, full) {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const day = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
  const time = `${pad(d.getHours())}:${pad(d.getMinutes())}`
  if (full) return `${day} ${time}`
  return day === when(new Date().toISOString(), true).slice(0, 10) ? time : day
}
const nameOf = (who) => (String(who || '').replace(/<[^<>]*>/g, '').replace(/"/g, '').trim() || String(who || ''))
const size = (n) => (n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`)

// Dark theme, followed live (racklist/theme.js sets it on <html>).
const root = document.documentElement
const watchDark = (f) => { const o = new MutationObserver(f); o.observe(root, { attributeFilter: ['data-lilak-theme'] }); return () => o.disconnect() }
const isDark = () => root.dataset.lilakTheme === 'dark'
// A mail's page is written for white paper. In dark the frame is turned over (mail.css) and its
// pictures turned back, so photos keep their colours.
// ponytail: CSS background pictures stay turned over; a real dark stylesheet per mail if that bothers.
const DARK_IMG = '<style>img,video,svg image{filter:invert(1) hue-rotate(180deg)}</style></head>'

function Message({ m, open, onToggle, onWrite }) {
  const dark = useSyncExternalStore(watchDark, isDark)
  const [body, setBody] = useState(null)
  const [images, setImages] = useState(false)
  const [err, setErr] = useState('')
  useEffect(() => {
    if (!open) return undefined
    let live = true
    getJson(`message/${m.id}?images=${images ? 1 : 0}`).then((b) => live && setBody(b), (e) => live && setErr(tr('ml_failed', e.message)))
    return () => { live = false }
  }, [open, images, m.id])
  const save = async (f) => {
    try {
      const blob = await (await api(`message/${m.id}/file/${f.n}`)).blob()
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob)
      a.download = f.name
      a.click()
      setTimeout(() => URL.revokeObjectURL(a.href), 1000)
    } catch { setErr(tr('ml_save_failed')) }
  }
  return (
    <article className={`ml-msg${open ? ' open' : ''}${m.unread ? ' unread' : ''}`}>
      <button type="button" className="ml-msg-head" aria-expanded={open} onClick={onToggle}>
        <span className="ml-who">{nameOf(m.sender)}</span>
        <span className="ml-when">{when(m.date, true)}</span>
      </button>
      {open && (
        <div className="ml-msg-body">
          <div className="ml-meta">
            <div><b>{tr('ml_c_who')}</b> {m.sender}</div>
            <div><b>{tr('ml_to')}</b> {m.recipients}</div>
            {m.cc && <div><b>{tr('ml_cc')}</b> {m.cc}</div>}
          </div>
          <div className="ml-acts">
            {['reply', 'all', 'forward'].map((mode) => (
              <button key={mode} type="button" className="rl-btn" onClick={() => onWrite(m.id, mode)}>{tr(`ml_w_${mode}`)}</button>
            ))}
          </div>
          {err && <p className="rl-msg rl-bad">{err}</p>}
          {!body && !err && <p className="rl-msg">{tr('ml_loading')}</p>}
          {body && body.blocked > 0 && !images && (
            <div className="ml-note">
              <button type="button" className="rl-btn" onClick={() => setImages(true)}>{tr('ml_show_images', body.blocked)}</button>
              <span className="rl-hint">{tr('ml_images_hint')}</span>
            </div>
          )}
          {body && body.html != null && (
            <iframe className={`ml-frame${dark ? ' dark' : ''}`} title={m.subject || tr('ml_no_subject')} srcDoc={dark ? body.html.replace('</head>', DARK_IMG) : body.html}
              sandbox="allow-popups allow-popups-to-escape-sandbox" referrerPolicy="no-referrer" />
          )}
          {body && body.html == null && <pre className="ml-text">{body.text}</pre>}
          {body && body.files.length > 0 && (
            <div className="ml-files">
              <span className="rl-hint">{tr('ml_files')}</span>
              {body.files.map((f) => (
                <button key={f.n} type="button" className="rl-btn ml-file" title={f.type} onClick={() => save(f)}>
                  {f.name} <i className="rl-hint">{size(f.size)}</i>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </article>
  )
}

/* The conversation's Gmail labels: × takes one off, the box puts one on (a name not there yet is made in Gmail too). */
function Tags({ msgs, colors, onPut }) {
  const [all, setAll] = useState(null)       // every label we know, asked for when the box opens
  const [q, setQ] = useState('')
  const [said, setSaid] = useState('')
  const have = [...new Set(msgs.flatMap((m) => m.labels || []))].filter((g) => !g.startsWith('\\'))
  const put = (action, label) => { setQ(''); setSaid(''); onPut(action, label).catch((e) => setSaid(tr('ml_mark_failed', e.message))) }
  const want = q.trim()
  const near = (all || []).filter((g) => !have.includes(g) && g.toLowerCase().includes(want.toLowerCase())).slice(0, 12)
  return (
    <div className="ml-tags">
      {have.map((g) => (
        <span key={g} className="ml-tag" style={tagStyle(colors, g)}>{g}
          <button type="button" className="ml-tag-x" aria-label={tr('ml_tag_off', g)} title={tr('ml_tag_off', g)} onClick={() => put('unlabel', g)}>×</button></span>))}
      {all
        ? <>
          <input className="rl-in" style={{ width: '16ch' }} value={q} autoFocus placeholder={tr('ml_tag_name')} aria-label={tr('ml_tag_name')} spellCheck={false}
            onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && want) put('label', want); if (e.key === 'Escape') setAll(null) }} />
          {near.map((g) => <button key={g} type="button" className="ml-tag ml-tag-pick" style={tagStyle(colors, g)} onClick={() => put('label', g)}>{g}</button>)}
          {want && !(all.includes(want) || have.includes(want)) && <button type="button" className="rl-btn" onClick={() => put('label', want)}>{tr('ml_tag_new', want)}</button>}
          <button type="button" className="rl-btn" onClick={() => setAll(null)}>{tr('ml_close')}</button>
        </>
        : <button type="button" className="rl-btn" onClick={() => getJson('labels').then((j) => setAll(j.labels), () => setAll([]))}>{tr('ml_tag_add')}</button>}
      {said && <span className="rl-warn" role="status">{said}</span>}
    </div>
  )
}

function Thread({ at, box, colors, onWrite, onChanged, onClose }) {
  const [msgs, setMsgs] = useState(null)
  const [open, setOpen] = useState({})
  const [err, setErr] = useState('')
  const [sure, setSure] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    setMsgs(null); setErr('')
    getJson(`thread?${qs({ account: at.account, thread: at.thread, box })}`).then((d) => {
      if (!live) return
      setMsgs(d.messages)
      const last = d.messages[d.messages.length - 1]
      setOpen(last ? { [last.id]: true } : {})
      // opened here = read on the mail server too (quietly: a failure leaves it unread on both sides)
      const unread = d.messages.filter((m) => m.unread).map((m) => m.id)
      if (unread.length) send('mark', 'POST', { ids: unread, action: 'read' }).then(() => onChanged(), () => {})
    }, (e) => live && setErr(tr('ml_failed', e.message)))
    return () => { live = false }
  }, [at.account, at.thread, box])
  if (!msgs) return <p className={`rl-msg${err ? ' rl-bad' : ''}`}>{err || tr('ml_loading')}</p>
  const inInbox = msgs.some((m) => (m.labels || []).includes('\\Inbox'))
  const act = async (action, leave) => {
    setBusy(true); setErr('')
    try {
      await send('mark', 'POST', { ids: msgs.map((m) => m.id), action })
      onChanged()
      if (leave) onClose()
      else setMsgs((ms) => ms.map((m) => ({ ...m, unread: action === 'unread', labels: action === 'inbox' ? [...(m.labels || []), '\\Inbox'] : m.labels })))
    } catch (e) { setErr(tr('ml_mark_failed', e.message)) }
    setBusy(false); setSure(false)
  }
  // shown at once, sent after (a login to the mail server takes a second or two); put back if it is refused
  const tag = async (action, label) => {
    const was = msgs
    setMsgs((ms) => ms.map((m) => ({ ...m, labels: [...(m.labels || []).filter((g) => g !== label), ...(action === 'label' ? [label] : [])] })))
    try {
      await send('mark', 'POST', { ids: was.map((m) => m.id), action, label })
      onChanged()
    } catch (e) { setMsgs(was); throw e }
  }
  return (
    <div className="ml-thread">
      <h2 className="ml-subject">{at.subject || tr('ml_no_subject')}</h2>
      {box !== 'trash' && box !== 'junk' && <Tags msgs={msgs} colors={colors} onPut={tag} />}
      <div className="ml-acts ml-acts-top">
        {box !== 'trash' && box !== 'junk' && inInbox && <button type="button" className="rl-btn" disabled={busy} onClick={() => act('archive', box === 'inbox')}>{tr('ml_archive')}</button>}
        {!inInbox && <button type="button" className="rl-btn" disabled={busy} onClick={() => act('inbox', box === 'trash' || box === 'junk')}>{tr('ml_to_inbox')}</button>}
        <button type="button" className="rl-btn" disabled={busy} onClick={() => act('unread', false)}>{tr('ml_unread')}</button>
        {box !== 'trash' && (sure
          ? <><button type="button" className="rl-btn rl-warn" disabled={busy} onClick={() => act('trash', true)}>{tr('ml_trash_yes')}</button>
            <button type="button" className="rl-btn" onClick={() => setSure(false)}>{tr('ml_send_back2')}</button></>
          : <button type="button" className="rl-btn" disabled={busy} onClick={() => setSure(true)}>{tr('ml_to_trash')}</button>)}
        {err && <span className="rl-warn" role="status">{err}</span>}
      </div>
      {msgs.map((m) => (
        <Message key={m.id} m={m} open={!!open[m.id]} onWrite={onWrite} onToggle={() => setOpen((o) => ({ ...o, [m.id]: !o[m.id] }))} />
      ))}
    </div>
  )
}

const b64 = (file) => new Promise((ok, no) => {
  const r = new FileReader()
  r.onload = () => ok(String(r.result).split(',')[1] || '')
  r.onerror = no
  r.readAsDataURL(file)
})
const people = (...lines) => lines.join(',').split(/[,;]/).filter((x) => x.includes('@')).length

/** One mail being written. Its state (`d`) is kept by the page, so changing tabs or moving the
 *  tab to the other side loses nothing. Sending is two presses (the second names who it goes
 *  to and from where), then a wait in which it can be called back.
 *  ponytail: a draft lives in this page only; reload and it is gone. Keep drafts on the server
 *  (Gmail's Drafts) with stage 4. */
function Compose({ id, d, set, from, onClose, guard, onChanged }) {
  const pick = useRef(null)
  // what the mail starts with: empty, or the answer to / the passing on of another
  useEffect(() => {
    if (d.loaded) return
    if (d.did) {                               // a draft saved earlier
      // reloaded while it was going out (oid): keep watching it
      getJson(`drafts/${d.did}`).then((c) => set({ files: [], keep: [], own: [], ...c, loaded: true, phase: d.oid ? 'wait' : 'edit' }),
        (e) => set({ loaded: true, phase: 'gone', say: tr('ml_failed', e.message) }))
      return
    }
    getJson(`compose?${qs({ mid: d.mid, mode: d.mode })}`).then(
      (c) => set({ ...c, bcc: '', keep: c.files.map((f) => f.n), own: [], loaded: true, phase: 'edit' }),
      (e) => set({ loaded: true, phase: 'edit', from: from[0] || '', to: '', cc: '', bcc: '', subject: '', text: '', files: [], keep: [], own: [], say: tr('ml_failed', e.message) }))
  }, [d.loaded])   // eslint-disable-line react-hooks/exhaustive-deps
  // while it waits (and until the server says how it went): ask once a second
  useEffect(() => {
    if (d.phase !== 'wait') return undefined
    const t = setInterval(() => getJson(`outbox/${d.oid}`).then((o) => {
      if (o.state === 'queued' || o.state === 'sending') set({ left: o.left, going: o.state === 'sending' })
      else {
        if (o.state === 'sent' && d.did) api(`drafts/${d.did}`, { method: 'DELETE' }).then(onChanged, () => {})
        if (o.state === 'sent') onChanged()
      }
      if (o.state !== 'queued' && o.state !== 'sending') set({ phase: o.state === 'sent' ? 'sent' : 'edit', did: o.state === 'sent' ? 0 : d.did, say: o.state === 'sent' ? (o.error ? tr('ml_sent_nocopy') : tr('ml_sent_ok'))
        : o.state === 'unknown' ? tr('ml_send_unknown') : o.state === 'cancelled' ? tr('ml_send_cancelled') : tr('ml_send_failed', o.error || '') })
    }, () => {}), 1000)
    return () => clearInterval(t)
  }, [d.phase, d.oid])   // eslint-disable-line react-hooks/exhaustive-deps
  // what is written is saved as a draft a moment after the typing stops
  const body = () => ({ from: d.from, to: d.to, cc: d.cc, bcc: d.bcc, subject: d.subject, text: d.text, reply_to: d.reply_to,
    forward_of: d.forward_of, files: d.files, keep: d.keep, own: d.own, by: d.by })
  const unsaved = d.loaded && d.phase === 'edit' && (d.rev || 0) !== (d.savedRev || 0)
  const keepDraft = () => {
    const rev = d.rev || 0
    return send(`drafts/${d.did || 0}`, 'PUT', body()).then((r) => { set({ did: r.id, savedRev: rev }); onChanged() }, () => set({ say: tr('ml_draft_failed') }))
  }
  useEffect(() => {
    if (!unsaved) return undefined
    const t = setTimeout(keepDraft, 1500)
    return () => clearTimeout(t)
  }, [d.rev, unsaved])   // eslint-disable-line react-hooks/exhaustive-deps
  // closing: a mail on its way stays in sight; anything else is a saved draft, so the tab may go
  useEffect(() => {
    guard(id, () => {
      if (d.phase === 'wait') return false
      if (unsaved) keepDraft()
      return true
    })
    return () => guard(id, null)
  })
  const drop = async () => {
    if (d.did) await api(`drafts/${d.did}`, { method: 'DELETE' }).catch(() => {})
    onChanged(); onClose()
  }
  if (!d.loaded) return <p className="rl-msg">{tr('ml_loading')}</p>
  if (d.phase === 'gone') return <p className="rl-msg rl-bad">{d.say}</p>
  const edit = d.phase === 'edit'
  const chg = (patch) => set({ ...patch, rev: (d.rev || 0) + 1, sure: false, say: '' })
  const put = (k) => (e) => chg({ [k]: e.target.value })
  const addFiles = async (e) => {
    const got = await Promise.all([...e.target.files].map(async (f) => ({ name: f.name, type: f.type, size: f.size, data: await b64(f) })))
    e.target.value = ''
    chg({ own: [...d.own, ...got] })
  }
  const go = async () => {
    set({ say: '', busy: true })
    const r = await fetch(`${PORTAL_BASE}/api/send`, { method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ from: d.from, to: d.to, cc: d.cc, bcc: d.bcc, subject: d.subject, text: d.text, reply_to: d.reply_to,
        forward_of: d.forward_of, forward_files: d.keep, files: d.own.map(({ name, type, data }) => ({ name, type, data })) }) }).catch(() => null)
    const j = r ? await r.json().catch(() => ({})) : {}
    if (r && r.status === 202) set({ phase: 'wait', oid: j.id, left: j.wait, busy: false })
    else set({ phase: 'edit', busy: false, say: tr('ml_send_refused', j.detail || (r ? r.status : tr('ml_no_answer'))) })
  }
  const callBack = async () => {
    const r = await api(`outbox/${d.oid}`, { method: 'DELETE' }).then((x) => x.json(), () => ({}))
    if (r.cancelled) set({ phase: 'edit', say: tr('ml_send_cancelled') })
  }
  const field = (k, label) => (
    <label className="ml-w-row"><span>{label}</span>
      <input className="rl-in" value={d[k] || ''} disabled={!edit} onChange={put(k)} spellCheck={false} autoComplete="off" /></label>
  )
  return (
    <div className="ml-write">
      <div className="ml-w-row"><span>{tr('ml_from')}</span>
        <span className="rl-seg">{from.map((a) => (
          <button key={a} type="button" className={`rl-btn${d.from === a ? ' on' : ''}`} aria-pressed={d.from === a} disabled={!edit}
            onClick={() => chg({ from: a })}>{a}</button>
        ))}</span>
      </div>
      {field('to', tr('ml_to'))}
      {field('cc', tr('ml_cc'))}
      {field('bcc', tr('ml_bcc'))}
      {field('subject', tr('ml_c_subject'))}
      <textarea className="rl-in ml-w-text" value={d.text || ''} disabled={!edit} onChange={put('text')} aria-label={tr('ml_body')} />
      <div className="ml-files">
        <span className="rl-hint">{tr('ml_files')}</span>
        {(d.files || []).map((f) => (
          <label key={`o${f.n}`} className="ml-w-file"><input type="checkbox" disabled={!edit} checked={d.keep.includes(f.n)}
            onChange={(e) => chg({ keep: e.target.checked ? [...d.keep, f.n] : d.keep.filter((n) => n !== f.n) })} /> {f.name} <i className="rl-hint">{size(f.size)}</i></label>
        ))}
        {d.own.map((f, i) => (
          <span key={`n${i}`} className="ml-w-file">{f.name} <i className="rl-hint">{size(f.size)}</i>
            {edit && <button type="button" className="rl-x" aria-label={tr('ml_file_drop', f.name)} onClick={() => chg({ own: d.own.filter((_, k) => k !== i) })}>×</button>}</span>
        ))}
        {edit && <button type="button" className="rl-btn" onClick={() => pick.current?.click()}>{tr('ml_file_add')}</button>}
        <input ref={pick} type="file" multiple hidden onChange={addFiles} />
      </div>
      <div className="ml-w-foot" role="status">
        {edit && <button type="button" className="rl-btn rl-go" disabled={d.busy || !people(d.to, d.cc, d.bcc)} onClick={() => set({ phase: 'sure', say: '' })}>{tr('ml_send')}</button>}
        {d.phase === 'sure' && <>
          <span className="ml-w-sure">{tr('ml_send_sure', d.from, people(d.to, d.cc, d.bcc))}</span>
          <button type="button" className="rl-btn rl-go" disabled={d.busy} onClick={go}>{tr('ml_send_yes')}</button>
          <button type="button" className="rl-btn" onClick={() => set({ phase: 'edit' })}>{tr('ml_send_back')}</button>
        </>}
        {d.phase === 'wait' && <>
          <span className="ml-w-sure">{d.going ? tr('ml_send_going') : tr('ml_send_wait', d.left ?? '')}</span>
          {!d.going && <button type="button" className="rl-btn" onClick={callBack}>{tr('ml_send_stop')}</button>}
        </>}
        {d.phase === 'sent' && <button type="button" className="rl-btn" onClick={onClose}>{tr('ml_close')}</button>}
        {edit && (d.sure
          ? <><button type="button" className="rl-btn rl-warn" onClick={drop}>{tr('ml_drop_yes')}</button>
            <button type="button" className="rl-btn" onClick={() => set({ sure: false })}>{tr('ml_send_back2')}</button></>
          : <button type="button" className="rl-btn" onClick={() => set({ sure: true })}>{tr('ml_drop')}</button>)}
        {edit && !d.say && d.did > 0 && !unsaved && <span className="rl-hint">{tr('ml_draft_saved')}</span>}
        {d.say && <span className={d.phase === 'sent' ? 'rl-hint' : 'rl-warn'}>{d.say}</span>}
      </div>
    </div>
  )
}

function Settings({ me, onClose, onSaved }) {
  const [name, setName] = useState(me.manager || '')
  const [said, setSaid] = useState('')
  const save = async () => {
    try {
      await api('manager', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ manager: name.trim() }) })
      setSaid(tr('ml_saved')); onSaved()
    } catch (e) { setSaid(tr('ml_failed', e.message)) }
  }
  return (
    <div className="ml-settings">
      <label className="ml-set-row">
        <span>{tr('ml_manager')}</span>
        <input className="rl-in" value={name} onChange={(e) => { setName(e.target.value); setSaid('') }} />
      </label>
      <span className="rl-hint">{tr('ml_manager_hint')}</span>
      <div className="ml-set-row">
        <button type="button" className="rl-btn rl-go" onClick={save}>{tr('ml_save')}</button>
        <button type="button" className="rl-btn" onClick={onClose}>{tr('ml_close')}</button>
        <span className="rl-hint" role="status">{said}</span>
      </div>
      <TagColors colors={me.tagColors || {}} onSaved={onSaved} />
      <Accounts onSaved={onSaved} />
      {me.admin && <Inbound on={me.inbound} onSaved={onSaved} />}
    </div>
  )
}

/* Mail for our own domain, handed in by a Cloudflare Email Worker (cloudflare/inbound-worker.js).
   Its key is made here and shown this once; a second press is asked for before an old key stops working. */
function Inbound({ on, onSaved }) {
  const [key, setKey] = useState('')
  const [sure, setSure] = useState('')
  const [said, setSaid] = useState('')
  const run = (method) => api('inbound-key', { method }).then((r) => r.json())
    .then((j) => { setKey(j.key || ''); setSure(''); setSaid(''); onSaved() }, (e) => { setSure(''); setSaid(tr('ml_failed', e.message)) })
  const ask = (method) => (on && sure !== method ? setSure(method) : run(method))
  return (
    <div className="ml-accts">
      <b>{tr('ml_in_title')}</b>
      <span className="rl-hint">{tr(on ? 'ml_in_on' : 'ml_in_off')}</span>
      <label className="ml-set-row"><span>INBOUND_URL</span><input className="rl-in ml-wide" readOnly value={new URL(`${PORTAL_BASE}/api/inbound`, window.location.href).href} onFocus={(e) => e.target.select()} /></label>
      {key && <label className="ml-set-row"><span>INBOUND_KEY</span><input className="rl-in ml-wide" readOnly value={key} onFocus={(e) => e.target.select()} /></label>}
      {key && <span className="rl-hint">{tr('ml_in_once')}</span>}
      <div className="ml-set-row">
        <button type="button" className={`rl-btn${sure === 'POST' ? ' rl-warn' : ''}`} onClick={() => ask('POST')}>{tr(sure === 'POST' ? 'ml_in_new_yes' : on ? 'ml_in_new' : 'ml_in_make')}</button>
        {on && <button type="button" className={`rl-btn${sure === 'DELETE' ? ' rl-warn' : ''}`} onClick={() => ask('DELETE')}>{tr(sure === 'DELETE' ? 'ml_in_shut_yes' : 'ml_in_shut')}</button>}
        {sure && <button type="button" className="rl-btn" onClick={() => setSure('')}>{tr('ml_send_back2')}</button>}
        <span className="rl-hint" role="status">{sure ? tr('ml_in_sure') : said}</span>
      </div>
    </div>
  )
}

const PALETTE = [['#fde3df', '#cc3a21'], ['#cc3a21', '#ffffff'], ['#e66550', '#ffffff'], ['#ffd6a2', '#a2350f'], ['#fcda83', '#4a3a00'], ['#44b984', '#0b4f30'],
  ['#0b804b', '#ffffff'], ['#98d7e4', '#0d3b44'], ['#2da2bb', '#ffffff'], ['#a4c2f4', '#1c4587'], ['#3c78d8', '#ffffff'], ['#ffffff', '#3c78d8'],
  ['#e4d7f5', '#5b2f9c'], ['#fcdee8', '#b6194a'], ['#efefef', '#434343'], ['#000000', '#ffffff']]

/* A colour for each label: press a label, then a swatch. Kept here (Gmail does not hand its colours out). */
function TagColors({ colors, onSaved }) {
  const [all, setAll] = useState([])
  const [at, setAt] = useState('')
  const [said, setSaid] = useState('')
  useEffect(() => { getJson('labels').then((j) => setAll(j.labels), () => {}) }, [])
  const names = [...new Set([...all, ...Object.keys(colors)])].sort((a, b) => a.localeCompare(b))
  const paint = (color) => send('tag-colors', 'PUT', { label: at, color }).then(() => { setSaid(''); onSaved() }, (e) => setSaid(tr('ml_failed', e.message)))
  if (!names.length) return null
  return (
    <div className="ml-accts">
      <b>{tr('ml_tc_title')}</b>
      <div className="ml-set-row">
        {names.map((g) => <button key={g} type="button" className={`ml-tag ml-tag-pick${at === g ? ' on' : ''}`} aria-pressed={at === g} style={tagStyle(colors, g)} onClick={() => setAt(at === g ? '' : g)}>{g}</button>)}
      </div>
      {at && <div className="ml-set-row">
        <span className="rl-hint">{tr('ml_tc_for', at)}</span>
        {PALETTE.map((c) => <button key={c.join()} type="button" className="ml-tag ml-tag-pick" style={{ background: c[0], color: c[1], borderColor: c[0] }} aria-label={c.join(' ')} onClick={() => paint(c)}>Aa</button>)}
        <button type="button" className="rl-btn" onClick={() => paint(null)}>{tr('ml_tc_none')}</button>
        {said && <span className="rl-warn" role="status">{said}</span>}
      </div>}
    </div>
  )
}

const GMAIL = { imap_host: 'imap.gmail.com', smtp_host: 'smtp.gmail.com', smtp_port: 465, smtp_mode: 'ssl' }
const OWN = { imap_host: '', smtp_host: 'smtp.mx.cloudflare.net', smtp_port: 465, smtp_mode: 'ssl', login: 'api_token', local: true }   // Cloudflare Email Sending; the password is an API token
const SMTP_ONLY = { imap_host: '', smtp_host: '', smtp_port: 25, smtp_mode: 'starttls' }
const ACCT_FIELDS = [['user', 22], ['from_name', 14], ['login', 12], ['imap_host', 16], ['smtp_host', 16], ['smtp_port', 5]]

/* The addresses this host logs in with. A password is typed in, never shown back: the row only says whether one is kept. */
function Accounts({ onSaved }) {
  const [rows, setRows] = useState(null)
  const [said, setSaid] = useState({})
  useEffect(() => { getJson('accounts').then((j) => setRows(j.accounts), () => setRows([])) }, [])
  if (!rows) return null
  const put = (i, v) => setRows((rs) => rs.map((r, k) => (k === i ? { ...r, ...v } : r)))
  const add = (preset) => setRows((rs) => [...rs, { name: '', fresh: true, user: '', from_name: '', login: '', ...preset }])
  const save = async (i) => {
    const { name, fresh, keychain, has_password, sure, ...body } = rows[i]
    setSaid((x) => ({ ...x, [i]: tr('ml_ac_saving') }))
    try {
      const got = await send(`accounts/${encodeURIComponent(name.trim())}`, 'PUT', body)
      put(i, { ...got, password: '', fresh: false })
      setSaid((x) => ({ ...x, [i]: got.login_test == null ? tr('ml_saved') : got.login_test === 'ok' ? tr('ml_ac_ok') : tr('ml_ac_bad', got.login_test) }))
      onSaved()
    } catch (e) { setSaid((x) => ({ ...x, [i]: tr('ml_failed', e.message) })) }
  }
  const cut = async (i) => {
    try {
      await api(`accounts/${encodeURIComponent(rows[i].name)}`, { method: 'DELETE' })
      setRows((rs) => rs.filter((_, k) => k !== i)); setSaid({}); onSaved()
    } catch (e) { put(i, { sure: false }); setSaid((x) => ({ ...x, [i]: tr('ml_failed', e.message) })) }
  }
  return (
    <div className="ml-accts">
      <b>{tr('ml_ac_title')}</b>
      {rows.map((r, i) => (
        <div key={i} className="ml-set-row">
          <input className="rl-in" style={{ width: '8ch' }} value={r.name} disabled={!r.fresh} placeholder={tr('ml_ac_name')} aria-label={tr('ml_ac_name')}
            onChange={(e) => put(i, { name: e.target.value })} spellCheck={false} autoComplete="off" />
          {ACCT_FIELDS.map(([k, w]) => (
            <input key={k} className="rl-in" style={{ width: `${w}ch` }} value={r[k] ?? ''} placeholder={tr(`ml_ac_${k}`)} aria-label={tr(`ml_ac_${k}`)} title={tr(`ml_ac_${k}`)}
              onChange={(e) => put(i, { [k]: e.target.value })} spellCheck={false} autoComplete="off" />))}
          {['ssl', 'starttls'].map((m) => (
            <button key={m} type="button" className={`rl-btn${r.smtp_mode === m ? ' on' : ''}`} aria-pressed={r.smtp_mode === m} onClick={() => put(i, { smtp_mode: m })}>{m}</button>))}
          {r.keychain
            ? <span className="rl-hint">{tr('ml_ac_keychain')}</span>
            : <input className="rl-in" style={{ width: '18ch' }} type="password" value={r.password || ''} autoComplete="new-password"
                placeholder={tr(r.has_password ? 'ml_ac_pw_kept' : 'ml_ac_pw')} aria-label={tr('ml_ac_pw')} onChange={(e) => put(i, { password: e.target.value })} />}
          <button type="button" className="rl-btn rl-go" onClick={() => save(i)}>{tr('ml_save')}</button>
          {r.sure
            ? <><button type="button" className="rl-btn rl-warn" onClick={() => cut(i)}>{tr('ml_ac_cut_yes')}</button>
              <button type="button" className="rl-btn" onClick={() => put(i, { sure: false })}>{tr('ml_send_back2')}</button></>
            : <button type="button" className="rl-btn" onClick={() => (r.fresh ? setRows((rs) => rs.filter((_, k) => k !== i)) : put(i, { sure: true }))}>{tr('ml_ac_cut')}</button>}
          <span className="rl-hint" role="status">{r.sure ? tr('ml_ac_cut_what') : said[i]}</span>
        </div>))}
      <div className="ml-set-row">
        <button type="button" className="rl-btn" onClick={() => add(GMAIL)}>{tr('ml_ac_add_gmail')}</button>
        <button type="button" className="rl-btn" onClick={() => add(SMTP_ONLY)}>{tr('ml_ac_add_smtp')}</button>
        <button type="button" className="rl-btn" onClick={() => add(OWN)}>{tr('ml_ac_add_own')}</button>
        <span className="rl-hint">{tr('ml_ac_hint')}</span>
      </div>
    </div>
  )
}

/* A label's colour, or its nearest parent's (Inst/ku/x takes Inst/ku's): [background, text]. */
function tagStyle(colors, g) {
  for (let k = g; colors && k; k = k.includes('/') ? k.slice(0, k.lastIndexOf('/')) : '') {
    const c = colors[k]
    if (Array.isArray(c)) return { background: c[0], color: c[1], borderColor: c[0] }
  }
  return undefined
}

const COLS = [
  { k: 'fav', w: 26, min: 26, fix: true },
  { k: 'num', w: 40, min: 30, fix: true, label: '#' },
  { k: 'date', w: 104, min: 70 },
  { k: 'who', w: 130, min: 70 },
  { k: 'to', w: 130, min: 70 },
  { k: 'kind', w: 52, min: 40 },
  { k: 'tags', w: 120, min: 50 },
  { k: 'subject', w: 520, min: 140 },
]

export default function App() {
  const [me, setMe] = useState(null)
  const [denied, setDenied] = useState('')
  const [box, setBox] = useState('inbox')
  const [addr, setAddr] = useState('')
  const [typed, setTyped] = useState('')
  const [q, setQ] = useState('')
  const [list, setList] = useState(null)
  const [more, setMore] = useState('')
  // Opened conversations are the rack's editor tabs. No storage key: a tab's name is a mail's
  // subject, and the browser's storage is shared by every service on this origin.
  // What is open stays open over a reload (as the other racks): the tabs by the frame, and for a
  // tab being written only where its text is — the saved draft's number, or what it answers.
  const panes = useEditorPanes('mail.panes')
  const split = usePaneSplit('mail.split')
  const [drafts, setDrafts] = useState(() => stored('mail.writes', {}))     // { tab id: the mail being written }
  const nth = useRef(Math.max(0, ...Object.keys(drafts).map((k) => +k.split(':')[1] || 0)))
  useEffect(() => {
    store('mail.writes', Object.fromEntries(Object.entries(drafts).filter(([k, d]) => d.phase !== 'sent' && panes.tabs.some((t) => t.id === k))
      .map(([k, d]) => [k, d.did ? { did: d.did, ...(d.phase === 'wait' && { oid: d.oid }) } : { mid: d.mid, mode: d.mode }])))
  }, [drafts, panes.tabs])
  useEffect(() => {          // a written tab with nothing behind it (sent before the reload) is closed
    panes.tabs.filter((t) => t.kind === 'write' && !drafts[t.id]).forEach((t) => panes.close(t.id))
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  const write = (mid = 0, mode = 'new') => {
    const id = `write:${nth.current += 1}`
    setDrafts((ds) => ({ ...ds, [id]: { mid, mode } }))
    panes.open({ id, kind: 'write', label: tr(mode === 'new' ? 'ml_new' : `ml_w_${mode}`) })
  }
  // a favourite is ours alone (not Gmail's star): painted at once, put back if saving fails
  const fav = (t) => {
    const paint = (on) => setList((l) => (l || []).map((x) => (x.account === t.account && x.thread === t.thread ? { ...x, fav: on } : x)))
    paint(!t.fav)
    send('fav', 'POST', { account: t.account, thread: t.thread, on: !t.fav }).catch(() => paint(t.fav))
  }
  const openDraft = (t) => {
    // a draft that is already being written in a tab is shown there, not opened twice
    const id = Object.keys(drafts).find((k) => drafts[k].did === t.draft) || `draft:${t.draft}`
    setDrafts((ds) => (ds[id] ? ds : { ...ds, [id]: { did: t.draft } }))
    panes.open({ id, kind: 'write', label: t.subject || tr('ml_new') })
  }
  const again = useRef(null)
  const findRef = useRef(null)
  useFindKey(findRef)
  const [busy, setBusy] = useState(false)
  const [settings, setSettings] = useState(false)
  const widths = useColumnWidths('mail.cols3', COLS)
  const seq = useRef(0)
  const menu = useRackMenu()
  const groups = useMenuGroups()
  const barBox = useRef(null)
  const spread = useTabSpread(barBox, BOXES.length, box, true)

  const loadMe = useCallback(() => getJson('me').then(setMe, (e) => setDenied(e.status === 403 ? tr('ml_denied') : tr('ml_failed', e.message))), [])
  useEffect(() => { loadMe() }, [loadMe])
  // the search runs a moment after the typing stops
  useEffect(() => { const t = setTimeout(() => setQ(typed.trim()), 300); return () => clearTimeout(t) }, [typed])

  const load = useCallback((before = '', quiet = false) => {
    const mine = ++seq.current
    if (!before && !quiet) setList(null)
    const ask = box === 'drafts'             // mails being written are kept by this service, not in a folder
      ? getJson('drafts').then((d) => ({ more: '', threads: d.drafts.map((x) => ({ ...x, draft: x.id, account: 'draft', thread: String(x.id),
        recipients: x.to, sender: '', count: 1, unread: 0 })) }))
      : getJson(`threads?${qs({ box, addr, q, before })}`)
    ask.then((d) => {
      if (mine !== seq.current) return            // a newer question was asked meanwhile
      setList((cur) => (before ? [...(cur || []), ...d.threads] : d.threads))
      setMore(d.more)
    }, (e) => mine === seq.current && setDenied(tr('ml_failed', e.message)))
  }, [box, addr, q])
  useEffect(() => { if (me) load() }, [me && 1, load])   // eslint-disable-line react-hooks/exhaustive-deps

  const fetchNow = async () => {
    setBusy(true)
    const was = me?.status?.at
    try {
      await api('sync', { method: 'POST' })
      for (let i = 0; i < 30; i += 1) {         // until the fetch reports back, a minute at most
        await new Promise((r) => { setTimeout(r, 2000) })
        const now = await getJson('me')
        if (now.status.at !== was) { setMe(now); break }
      }
      load()
    } catch { /* the status line says what happened */ }
    setBusy(false)
  }

  if (denied) return <p className="rl-msg rl-bad">{denied}</p>
  const cols = widths.sized(COLS, 4000).map((c) => ({ ...c, label: c.k === 'fav' ? '' : c.label || tr(`ml_c_${c.k}`) }))
  if (!me) return <RackSkeleton cols={cols} />
  const st = me.status || {}
  const idOf = (t) => (t.draft ? `draft:${t.draft}` : `${t.account}:${t.thread}`)
  again.current = () => load('', true)        // after a change made here: no flash of 'loading'
  const showEdit = panes.showing
  // as the rack frame (racklist/list.js): editors on both sides share the room, the list steps out
  const showList = !showEdit || (panes.cols.length < 2 && !panes.full)
  const shown = new Set(showEdit ? panes.cols.map((c) => panes.current(c)?.id) : [])
  const lay = paneLayout(panes, showList, showEdit)
  const ps = paneStyles(lay, split)
  const editorPane = (c, style) => {
    const etab = panes.current(c)
    return (
      <div key={c} className="rl-pane rl-epane" data-col={c} onMouseDown={() => { if (c !== FULL) panes.setCol(c) }} style={showEdit ? style : { display: 'none' }}>
        <RackPaneStrip panes={panes} col={c} name={(t) => (t.kind === 'write' ? drafts[t.id]?.subject : '')} />
        {etab && etab.kind === 'write' && drafts[etab.id] && (
          <div className="rl-edit" key={etab.id}>
            <Compose id={etab.id} d={drafts[etab.id]} from={me.addresses} guard={panes.guard} onClose={() => panes.close(etab.id)} onChanged={() => again.current?.()}
              set={(patch) => setDrafts((ds) => (ds[etab.id] ? { ...ds, [etab.id]: { ...ds[etab.id], ...patch } } : ds))} />
          </div>
        )}
        {etab && etab.kind !== 'write' && <div className="rl-edit" key={etab.id}><Thread at={etab} box={etab.box} colors={me.tagColors} onWrite={write} onChanged={() => again.current?.()} onClose={() => panes.close(etab.id)} /></div>}
      </div>
    )
  }
  const boxTabs = BOXES.map((b) => ({ id: b, label: tr(`ml_${b}`) }))
  const newBtn = <button type="button" className="rl-btn rl-new" onClick={() => write()}>{tr('ml_new_btn')}</button>
  const byAddr = box !== 'drafts'            // drafts are not kept by address
  // The rack frame (racklist service.jsx): title bar with the menu button and the boxes as tabs,
  // the menu column, the list beside what is open, and the foot with the status and the search.
  return (
    <div className="rl" style={brandStyle()}>
      <section className="rl-mod rl-mod-rail">
        <RackBar box={barBox} spread={spread} open={menu.open} tabCount={boxTabs.length}
          tools={panes.count > 0 && panes.hidden && <RackPaneTools panes={panes} />}
          menu={<RackMenu m={menu} label={tr('rk_menu')} lit={!!addr && byAddr} beside={<BarIcon icon="plus" title={tr('ml_new')} onClick={() => write()} />} />}
          beforeReload={<button type="button" className="rl-reload" title={tr(busy ? 'ml_fetching' : 'ml_fetch')} disabled={busy} onClick={fetchNow}>
            <KitIcon name="download-simple" size={17} className="rl-ic" /></button>}
          last={me.admin && (
            <button type="button" className={`rl-reload${settings ? ' on' : ''}`} title={tr('ml_settings')} aria-pressed={settings}
              onClick={() => setSettings((x) => !x)}><KitIcon name="gear-six" size={17} className="rl-ic" /></button>
          )}
          tabs={<RackTabs tabs={boxTabs} active={box} fixed={BOXES} onPick={setBox} />} />
        <RackRail open={menu.open} groups={groups}>
          <MenuRow icon="gear-six" title={tr('rk_menu_service')}>
            {newBtn}
            <button type="button" className="rl-btn" disabled={busy} onClick={fetchNow}>{tr(busy ? 'ml_fetching' : 'ml_fetch')}</button>
            <button type="button" className="rl-btn" title={tr('rk_reload_service')} onClick={() => window.location.reload()}>{tr('rk_reload')}</button>
            {me.admin && <button type="button" className={`rl-btn${settings ? ' on' : ''}`} onClick={() => setSettings((x) => !x)}>{tr('ml_settings')}</button>}
          </MenuRow>
          {/* What the title bar has while this column is shut. */}
          <MenuRow icon="tabs" title={tr('rk_menu_tabs')}>
            <button type="button" data-spread className={`rl-btn${spread.all ? ' on' : ''}`} disabled={!spread.all && !spread.over}
              aria-expanded={spread.all} title={tr(spread.all ? 'rk_tabs_one_row' : 'rk_tabs_all')} onClick={() => spread.setAll((a) => !a)}>{tr(spread.all ? 'rk_menu_tabs_one' : 'rk_menu_tabs_all')}</button>
            {panes.count > 0 && panes.hidden && (
              <button type="button" className="rl-btn on" title={tr('rk_show_editors', panes.count)} onClick={() => panes.setHidden(false)}>{tr('rk_hidden_editors', panes.count)}</button>
            )}
          </MenuRow>
          <MenuRow extra icon="envelope" title={tr('ml_addr')}>
            {byAddr && ['', ...me.addresses].map((a) => (
              <button key={a || 'any'} type="button" className={`rl-btn${addr === a ? ' on' : ''}`} aria-pressed={addr === a} onClick={() => setAddr(a)}>
                {a || tr('ml_any_addr')}
              </button>
            ))}
          </MenuRow>
        </RackRail>
        <div className="rl-body">
          {lay.left.map((c) => editorPane(c, ps.left))}
          {ps.before && <div {...ps.before} />}
          {showList && <div className={`rl-pane ml-list${showEdit ? ' has-open' : ''}`} style={ps.list}>
            {settings && <Settings me={me} onClose={() => setSettings(false)} onSaved={loadMe} />}
            {!list ? <RackSkeleton cols={cols} /> : <RackTable cols={cols} onDrag={widths.drag('')}>
              {(list || []).map((t, i) => (
                <RackRow key={`${t.account}:${t.thread}`} cols={cols} tone={{ date: 'dim' }}
                  className={`ml-row${t.unread ? ' unread' : ''}${shown.has(idOf(t)) ? ' on' : ''}`}
                  onClick={() => (t.draft ? openDraft(t) : panes.open({ id: idOf(t), label: t.subject || tr('ml_no_subject'), subject: t.subject, account: t.account, thread: t.thread, box }))}
                  cell={{
                    num: i + 1,
                    fav: !t.draft && (
                      <button type="button" className={`ml-env${t.fav ? ' on' : ''}`} aria-pressed={!!t.fav} title={tr(t.fav ? 'ml_unfav' : 'ml_fav')}
                        onClick={(e) => { e.stopPropagation(); fav(t) }}><KitIcon name={t.unread ? 'envelope' : 'envelope-open'} size={16} weight={t.fav ? 'fill' : undefined} /></button>
                    ),
                    who: <>{t.draft ? '' : nameOf(t.sender)}{t.count > 1 && <i className="ml-count"> {t.count}</i>}</>,
                    to: String(t.recipients || '').split(',').map(nameOf).join(', '),
                    kind: t.kind ? tr(`ml_kind_${t.kind}`) : '',
                    tags: (t.tags || []).map((g) => <span key={g} className="ml-tag" style={tagStyle(me.tagColors, g)}>{g}</span>),
                    subject: <>{t.by && <i className="ml-count">[{t.by}] </i>}{t.attach && <i className="ml-clip" aria-label={tr('ml_files')}>📎 </i>}<span className="ml-subj">{t.subject || tr('ml_no_subject')}</span><i className="ml-snip"> — {t.snippet}</i></>,
                    date: when(t.date),
                  }} />
              ))}
              {list && !list.length && <p className="rl-msg">{tr(q ? 'ml_no_match' : 'ml_none')}</p>}
              {list && more && <p className="rl-msg"><button type="button" className="rl-btn" onClick={() => load(more)}>{tr('ml_more')}</button></p>}
            </RackTable>}
          </div>}
          {ps.after && <div {...ps.after} />}
          {lay.right.map((c) => editorPane(c, ps.right))}
        </div>
        <footer className="rl-foot">
          <FootFind inputRef={findRef} value={typed} onChange={setTyped} hint={tr('ml_search')} />
          <span className="rl-foot-note rl-foot-who" role="status">
            <span className="rl-foot-name">{tr('ml_title')}</span>
            {' · '}{st.error ? tr('ml_error', st.error) : st.at ? tr('ml_last', when(st.at, true)) : tr('ml_never')}
          </span>
          <span className="rl-sp" />
          <span className="rl-mono">{list && list.length ? tr('rk_n_rows', list.length) : ''}</span>
        </footer>
      </section>
    </div>
  )
}
