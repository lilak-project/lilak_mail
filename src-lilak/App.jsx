/**
 * mail — the reading screen (stage 2, read only): boxes and addresses on the left,
 * conversations in the middle, the open conversation on the right.
 *
 * A mail's HTML never touches this page: the backend strips it to plain markup and
 * hands back a whole page with a CSP that loads nothing, shown in a sandboxed frame
 * (no scripts, no same-origin). Images load only after the reader presses the button.
 */
import './strings.js'
import { Fragment, useCallback, useEffect, useRef, useState, useSyncExternalStore, useMemo, useLayoutEffect } from 'react'
import { createPortal } from 'react-dom'
import { tr } from 'lilak-ui/i18n.jsx'
import { Icon as KitIcon } from 'lilak-ui'
import Select, { Combo, List } from 'lilak-ui/components/Select.jsx'
import { frameKeys, useFacetFilter, FacetRows, FilteredRows, bumpSort, asSorts, bySome, RackTable, RackRow, useSelection, RackTabs, RackBar, BarIcon, FootFind, useFindKey, useRackKeys, useAltKeys, colInUse, RackMenu, RackRail, MenuRow, useRackMenu, useEditorPanes, usePaneSplit, RackPaneStrip, RackReopen, paneLayout, paneStyles, FULL, LEFT, SettingCard, RackSwitch, RackField, McpRoute, PORTAL_BASE, authHeaders, brandStyle, useColumnWidths, IconButton, meClass, useMe, RackLinks, RackFrame, serviceColor, takeOpenRequest } from 'racklist'
import { useMenuGroups } from 'racklist/menu.jsx'
import { IC, IC_ROW } from 'racklist/iconsize.js'
import { useTabSpread } from 'racklist/panes.jsx'
import { keepAlive, load as stored, onShownAgain, save as store } from 'racklist/portal.js'
import { RackSkeleton } from 'racklist/table.jsx'
import { RackX, Ico } from 'racklist/iconbutton.jsx'
import { press } from 'racklist/press.js'
import { emailOf, loadPeople, namesakes, openPerson, opener, personOf, register, usePeople } from './people.js'
import { fitText } from './fit.js'

const WRITE_ICON = { reply: 'reply', all: 'arrow-bend-double-up-left', forward: 'arrow-bend-up-right' }

const BOXES = ['inbox', 'sent', 'drafts', 'all', 'trash', 'junk']

/** Actions of one kind behind one button, as wide as the info mark: pressed, they drop down like a record's links. */
function ActGroup({ items, className = '', disabled }) {
  const [open, setOpen] = useState(false)
  const btn = useRef(null)
  const menu = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    const esc = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setOpen(false) } }
    window.addEventListener('keydown', esc, true)
    return () => window.removeEventListener('keydown', esc, true)
  }, [open])
  const name = (i) => i.label.split(' — ')[0]      // the tips read "name — what it does"
  const title = items.map(name).join(' · ')
  return (
    <>
      <button ref={btn} type="button" className={`rl-btn rl-to ml-group ${className}${open ? ' on' : ''}`} title={title} aria-label={title}
        aria-expanded={open} disabled={disabled} {...press(() => setOpen(!open))}>
        <KitIcon name={items[0].icon} size={IC} /><KitIcon name="caret-down" size={IC_ROW} /></button>
      {open && createPortal(
        <List role="group" className="rl-links-list" anchor={btn} menu={menu} shut={() => setOpen(false)} n={items.length}>
          {items.map((i) => <button type="button" key={i.icon} title={i.label} onClick={() => { setOpen(false); i.run() }}><KitIcon name={i.icon} size={IC} /><span>{name(i)}</span></button>)}
        </List>, document.body)}
    </>
  )
}

async function api(path, opts = {}) {
  const r = await fetch(`${PORTAL_BASE}/api/${path}`, { ...opts, headers: { ...authHeaders(), ...(opts.headers || {}) } })
  if (!r.ok) {
    // the name of what failed, when the backend gives one ("… (TimeoutError)."): the number alone says nothing
    const why = (await r.json().catch(() => null))?.detail?.match?.(/\((\w+)\)\.?$/)?.[1]
    throw Object.assign(new Error(why ? `${r.status} ${why}` : String(r.status)), { status: r.status })
  }
  return r
}
const getJson = (path) => api(path).then((r) => r.json())
const send = (path, method, body) => api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then((r) => {
  // read or moved: the portal asks for the icon's number again now, not in a minute
  if (path === 'mark' && window.top !== window) window.top.postMessage({ type: 'lilak:saved' }, window.location.origin)
  return r.json()
})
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
const headerName = (who) => String(who || '').replace(/<[^<>]*>/g, '').replace(/"/g, '').trim()
const nameOf = (who) => personOf(who)?.label || headerName(who) || String(who || '')
const size = (n) => (n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`)

// Dark theme, followed live (racklist/theme.js sets it on <html>).
const root = document.documentElement
const watchDark = (f) => { const o = new MutationObserver(f); o.observe(root, { attributeFilter: ['data-lilak-theme'] }); return () => o.disconnect() }
const isDark = () => root.dataset.lilakTheme === 'dark'
// A mail's page is written for white paper. In dark the frame is turned over (mail.css) and its
// pictures turned back, so photos keep their colours.
// ponytail: CSS background pictures stay turned over; a real dark stylesheet per mail if that bothers.
const DARK_IMG = '<style>img,video,svg image{filter:invert(1) hue-rotate(180deg)}</style></head>'

// a field's name in the info rows: its sign, then the word
const Label = ({ icon, n, children }) => <div className="rl-fl"><KitIcon name={icon} size={IC_ROW} />{children}{n > 1 && <span className="rl-hint">{n}</span>}</div>

// a recipient row's name: with several it folds the row to one line (mail.css .ml-shut), and starts folded
function FoldLabel({ icon, n, children }) {
  const [shut, setShut] = useState(true)
  const ref = useRef(null)
  // shut: the addresses that do not fit are put away from the first cut one, and "+n" says how many
  useLayoutEffect(() => {
    const value = ref.current?.nextElementSibling
    if (!value) return undefined
    const fit = () => {
      const list = value.querySelector('.ml-people, .ml-names') || value
      const items = [...list.querySelectorAll(list.matches('.ml-people') ? ':scope > .ml-chip, :scope > .ml-auth' : ':scope > *')]
      items.forEach((e) => { e.style.display = '' })
      delete list.dataset.more
      if (!shut || value.contains(document.activeElement) || !items.length) return
      const { right } = list.getBoundingClientRect()
      if (items[items.length - 1].getBoundingClientRect().right <= right) return
      const i = Math.max(1, items.findIndex((e) => e.getBoundingClientRect().right > right - 48))
      items.slice(i).forEach((e) => { e.style.display = 'none' })
      list.dataset.more = `+${items.length - i}`
    }
    const later = () => setTimeout(fit, 0)
    const press = (e) => { if (e.target.dataset.more && !e.target.matches('.ml-people')) setShut(false) }   // the "+n" itself
    const sized = new ResizeObserver(fit)
    const changed = new MutationObserver(fit)
    sized.observe(value)
    changed.observe(value, { childList: true, subtree: true })
    value.addEventListener('focusin', later)
    value.addEventListener('focusout', later)
    value.addEventListener('click', press)
    fit()
    return () => {
      sized.disconnect(); changed.disconnect()
      value.removeEventListener('focusin', later)
      value.removeEventListener('focusout', later)
      value.removeEventListener('click', press)
    }
  }, [shut, n > 1])   // eslint-disable-line react-hooks/exhaustive-deps
  if (!(n > 1)) return <Label icon={icon}>{children}</Label>
  const flip = () => setShut(!shut)
  return (
    <div ref={ref} className={`rl-fl ml-foldl${shut ? ' ml-shut' : ''}`} role="button" tabIndex={0} aria-expanded={!shut} title={tr('ml_tip_fold')}
      onClick={flip} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip() } }}>
      <KitIcon name={icon} size={IC_ROW} />{children}
    </div>
  )
}
const Nth = ({ p }) => (p.nth ? <sup className="ml-nth">{p.nth}</sup> : null)
/* Someone authors knows wears note's person chip; anyone else is what the mail says. */
const Person = ({ who, plain }) => {      // plain: inside a button of its own, where the chip is only shown
  const p = personOf(who)
  const mine = meClass([p && { id: p.id }, emailOf(who)].filter(Boolean))      // my own name, in my colour (authors: "나로 지정")
  if (!p) return mine ? <span className="rl-me">{nameOf(who)}</span> : nameOf(who)
  const chip = { className: `rl-auth${p.shared ? ' rl-shared' : ''}${mine}`, title: emailOf(who) }
  return plain ? <span {...chip}>{p.label}<Nth p={p} /></span>
    : <button type="button" {...chip} onClick={(e) => { e.stopPropagation(); openPerson(p) }}>{p.label}<Nth p={p} /></button>
}
// a comma after a bare name (a chip has its own edge)
const People_ = ({ line }) => {
  const all = pieces(line)
  return (
    <span className="ml-names">
      {all.map((w, i) => <Fragment key={`${w}${i}`}>{i > 0 && !personOf(all[i - 1]) && ', '}<Person who={w} /></Fragment>)}
    </span>
  )
}
// in a column: the first one, how many more were sent to, and how many in Cc
const Short = ({ to, cc }) => {
  const [a, c] = [pieces(to), pieces(cc)]
  const tip = [[tr('ml_to'), a], [tr('ml_cc'), c]].filter(([, l]) => l.length).map(([k, l]) => `${k}: ${l.map(nameOf).join(', ')}`).join('\n')
  return (
    <span className="ml-names" title={a.length + c.length > 1 ? tip : undefined}>
      {a.length > 0 && <Person who={a[0]} />}
      {a.length + c.length > 1 && <span>+{a.length > 1 ? a.length - 1 : ''}{c.length > 0 && `(${c.length})`}</span>}
    </span>
  )
}

/* An address not in authors yet: its name, a nickname and a short affiliation, and it is one of them. */
function Register({ who, onDone }) {
  const { doc } = usePeople()
  const email = emailOf(who)
  const shown = headerName(who)
  const [f, setF] = useState({ name: shown.includes('@') ? '' : shown, nick: '', affil: '', kind: '' })
  const [say, setSay] = useState('')
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value })
  const same = namesakes(doc, f.name, f.kind === 'shared')
  const save = () => {
    if (!f.name.trim()) { setSay(tr('ml_reg_need')); return }
    setSay(tr('ml_loading'))
    register({ email, ...f }).then(onDone, (e) => setSay(tr('ml_failed', e.message)))
  }
  const keys = (e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) save(); if (e.key === 'Escape') { e.stopPropagation(); onDone() } }
  return (
    <div className="ml-reg" onKeyDown={keys}>
      <b>{email}</b>
      {[['', 'ml_reg_person'], ['shared', 'ml_reg_shared']].map(([v, k]) => (
        <button key={k} type="button" className={`rl-btn${f.kind === v ? ' on' : ''}`} aria-pressed={f.kind === v} onClick={() => setF({ ...f, kind: v })}>{tr(k)}</button>
      ))}
      <input className="rl-in" autoFocus aria-label={tr('ml_reg_name')} placeholder={tr('ml_reg_name')} value={f.name} onChange={set('name')} />
      <input className="rl-in" aria-label={tr('ml_reg_nick')} placeholder={tr('ml_reg_nick')} value={f.nick} onChange={set('nick')} />
      <Combo className="rl-in" aria-label={tr('ml_reg_affil')} placeholder={tr('ml_reg_affil')} value={f.affil}
        options={(doc?.affiliations || []).map((x) => x.name).filter(Boolean)} onChange={(v) => setF({ ...f, affil: v })} />
      <button type="button" className="rl-btn" onClick={save}>{tr(same.length === 1 ? 'ml_reg_add' : 'ml_reg_save')}</button>
      <button type="button" className="rl-btn" onClick={onDone}>{tr('ml_reg_cancel')}</button>
      {(say || same.length === 1) && <span className="rl-hint">{say || tr('ml_reg_same')}</span>}
    </div>
  )
}

/* A mail's address line: who is known by their name here, who is not with a button to make them known. */
function Who({ line }) {
  const { doc } = usePeople()
  const [open, setOpen] = useState('')
  return (
    <div className="rl-fv ml-whos">
      {pieces(line).map((w, i, all) => (
        <span key={`${w}${i}`} title={w}>{personOf(w) ? <Person who={w} /> : w}
          {doc && !personOf(w) && emailOf(w) && <button type="button" className="ml-reg-on" title={tr('ml_reg')} aria-label={tr('ml_reg')}
            onClick={() => setOpen(w)}><KitIcon name="plus" size={IC} /></button>}{!personOf(w) && i < all.length - 1 && ','}</span>
      ))}
      {open && <Register who={open} onDone={() => setOpen('')} />}
    </div>
  )
}

// what an attached file can be shown as here, by its name alone. The type is ours, never the mail's:
// an HTML or SVG must not open as a page of this site.
const SHOWN = { pdf: 'application/pdf', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp' }
const viewType = (name) => {
  const ext = String(name).split('.').pop().toLowerCase()
  return SHOWN[ext] || (/^(txt|md|csv|log|json|py|c|cpp|h|sh|tex|ya?ml)$/.test(ext) ? 'text/plain' : '')
}
function download(name, blob) {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
/* Press a file: one we can show opens over the page, anything else is saved. `get` brings its bytes. */
function useFiles(fail) {
  const [seen, setSeen] = useState(null)
  const open = async (name, get) => {
    try {
      const blob = await get()
      const type = viewType(name)
      if (!type || (type === 'text/plain' && blob.size > 1 << 20)) { download(name, blob); return }
      setSeen({ name, type, blob, ...(type === 'text/plain' ? { text: await blob.text() } : { url: URL.createObjectURL(new Blob([blob], { type })) }) })
    } catch { fail(tr('ml_save_failed')) }
  }
  return [open, seen && <FileView f={seen} onClose={() => setSeen(null)} />]
}
function FileView({ f, onClose }) {
  useEffect(() => () => { if (f.url) URL.revokeObjectURL(f.url) }, [f.url])
  useEffect(() => {
    const key = (e) => { if (e.key === 'Escape') { e.stopPropagation(); onClose() } }
    window.addEventListener('keydown', key, true)
    return () => window.removeEventListener('keydown', key, true)
  })
  return createPortal(
    <div className="ml-view" role="dialog" aria-label={f.name}>
      <div className="ml-view-bar">
        <span>{f.name}</span>
        <button type="button" className="rl-btn" onClick={() => download(f.name, f.blob)}>{tr('ml_download')}</button>
        <button type="button" className="rl-btn" autoFocus onClick={onClose}>{tr('ml_close')}</button>
      </div>
      {f.text != null ? <pre className="ml-view-body">{f.text}</pre>
        : f.type === 'application/pdf' ? <iframe className="ml-view-body" title={f.name} src={f.url} />
          : <div className="ml-view-body"><img src={f.url} alt={f.name} /></div>}
    </div>, document.body)
}
const fromMail = (mid, n) => async () => (await api(`message/${mid}/file/${n}`)).blob()
const fromData = (data) => async () => new Blob([Uint8Array.from(atob(data), (c) => c.charCodeAt(0))])

function Message({ m, n, of, one }) {
  const dark = useSyncExternalStore(watchDark, isDark)
  const [body, setBody] = useState(null)
  const [images, setImages] = useState(() => !!localStorage.getItem('mail.images'))   // Settings: show them without asking
  const [err, setErr] = useState('')
  useEffect(() => {
    let live = true
    getJson(`message/${m.id}?images=${images ? 1 : 0}`).then((b) => live && setBody(b), (e) => live && setErr(tr('ml_failed', e.message)))
    return () => { live = false }
  }, [open, images, m.id])
  const [openFile, viewer] = useFiles(setErr)
  const files = body?.files.length > 0 && body.files.map((f) => (
    <button key={f.n} type="button" className="rl-btn ml-file" title={tr(viewType(f.name) ? 'ml_tip_open' : 'ml_download')} onClick={() => openFile(f.name, fromMail(m.id, f.n))}>
      {f.name} <i className="rl-hint">{size(f.size)}</i>
    </button>
  ))
  return (
    <article className="ml-msg">
      {viewer}
      <div className="ml-msg-head">
        <span className="ml-who"><b className="ml-no">{n}/{of}</b> <Person who={m.sender} /></span>
        <span className="ml-when">{when(m.date, true)}</span>
      </div>
      {(
        <div className="ml-msg-body">
          {/* as a rack record (rack.css .rl-rec): a name, then what it is */}
          <div className="ml-fold"><div><div className="rl-rec">
            <Label icon="send">{tr('ml_c_who')}</Label><Who line={m.sender} />
            <FoldLabel icon="envelope-simple" n={pieces(m.recipients).length}>{tr('ml_to')}</FoldLabel><Who line={m.recipients} />
            {m.cc && <><FoldLabel icon="users" n={pieces(m.cc).length}>{tr('ml_cc')}</FoldLabel><Who line={m.cc} /></>}
            {one && <><Label icon="calendar">{tr('ml_c_date')}</Label><div className="rl-fv">{when(m.date, true)}</div></>}
            {files && <><Label icon="attach">{tr('ml_files')}</Label><div className="rl-fv ml-files">{files}</div></>}
          </div></div></div>
          {err && <p className="rl-msg rl-bad">{err}</p>}
          {!body && !err && <p className="rl-msg">{tr('ml_loading')}</p>}
          {body && body.blocked > 0 && !images && (
            <div className="ml-note">
              <button type="button" className="rl-btn" title={tr('ml_images_hint')} onClick={() => setImages(true)}>{tr('ml_show_images', body.blocked)}</button>
              <span className="rl-hint">{tr('ml_images_hint')}</span>
            </div>
          )}
          {body && body.html != null && (
            <iframe className={`ml-frame${dark ? ' dark' : ''}`} title={m.subject || tr('ml_no_subject')} srcDoc={dark ? body.html.replace('</head>', DARK_IMG) : body.html}
              sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox" referrerPolicy="no-referrer"
              /* never allow-scripts: with same-origin it undoes the sandbox */
              onLoad={(e) => { frameKeys(e.currentTarget); fitText(e.currentTarget) }} />
          )}
          {body && body.html == null && (
            <pre className="ml-text">{(body.parts || [[false, body.text]]).map(([q, t], i) => q
              ? <details key={i} className="ml-q"><summary title={tr('ml_quote')}>⋯</summary>{t}</details>
              : t)}</pre>
          )}
          {files && (
            <div className="ml-files">
              <span className="rl-hint">{tr('ml_files')}</span>
              {files}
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
          <RackX aria-label={tr('ml_tag_off', g)} title={tr('ml_tag_off', g)} onClick={() => put('unlabel', g)} /></span>))}
      {all
        ? <>
          <input className="rl-in" style={{ width: '16ch' }} value={q} autoFocus placeholder={tr('ml_tag_name')} aria-label={tr('ml_tag_name')} spellCheck={false}
            onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && want) put('label', want); if (e.key === 'Escape') setAll(null) }} />
          {near.map((g) => <button key={g} type="button" className="ml-tag ml-tag-pick" style={tagStyle(colors, g)} onClick={() => put('label', g)}>{g}</button>)}
          {want && !(all.includes(want) || have.includes(want)) && <button type="button" className="rl-btn" onClick={() => put('label', want)}>{tr('ml_tag_new', want)}</button>}
          <button type="button" className="rl-btn" onClick={() => setAll(null)}>{tr('ml_close')}</button>
        </>
        : <IconButton icon="tagFill" make title={tr('ml_tip_tag')} onClick={() => getJson('labels').then((j) => setAll(j.labels), () => setAll([]))} />}
      {said && <span className="rl-warn" role="status">{said}</span>}
    </div>
  )
}

function Thread({ noLinks, at, box, colors, active, flip, draft, compose, onWrite, onChanged, onClose, onLeave, openRecord, openItem, solo }) {
  const [msgs, setMsgs] = useState(null)
  const [fly, setFly] = useState(null)       // the open trail: null shut, {} open over the mail, a fixed place when it opens away from it
  const flyT = useRef(0)
  const [sel, setSel] = useState(0)          // the mail shown; none chosen = the newest
  const [err, setErr] = useState('')
  const [sure, setSure] = useState(false)
  const [busy, setBusy] = useState(false)
  const [info, setInfo] = useState(() => !!localStorage.getItem('mail.info'))   // one choice for every mail, kept
  useEffect(() => {
    let live = true
    setMsgs(null); setErr('')
    getJson(`thread?${qs({ account: at.account, thread: at.thread, box })}`).then((d) => {
      if (!live) return
      setMsgs(d.messages)
      setSel(draft ? 'draft' : 0)
      // opened here = read on the mail server too (quietly: a failure leaves it unread on both sides)
      const unread = d.messages.filter((m) => m.unread).map((m) => m.id)
      if (unread.length) send('mark', 'POST', { ids: unread, action: 'read' }).then(() => onChanged(), () => {})
    }, (e) => live && setErr(tr('ml_failed', e.message)))
    return () => { live = false }
  }, [at.account, at.thread, box])
  // j or } / k or {: the next and the one before, as down and up a list (in the pane in use, and not while typing)
  useEffect(() => {
    const ids = [...(msgs || []).map((m) => m.id), ...(draft ? ['draft'] : [])]
    if (!active || ids.length < 2) return undefined
    const on = (e) => {
      const el = document.activeElement
      if (e.metaKey || e.ctrlKey || e.altKey || (el && (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable))) return
      const d = e.key === 'j' || e.key === '}' ? 1 : e.key === 'k' || e.key === '{' ? -1 : 0
      if (!d) return
      e.preventDefault()
      setSel((v) => { const i = ids.indexOf(v); return ids[Math.max(0, Math.min(ids.length - 1, (i < 0 ? msgs.length - 1 : i) + d))] })
    }
    document.addEventListener('keydown', on)
    return () => document.removeEventListener('keydown', on)
  }, [active, msgs, draft])
  // what a person linked to this conversation (racklist links.jsx): null until read, and the button greyed till then.
  // Read again on coming back: the other end writes here too.
  const rid = `${at.account}:${at.thread}`
  const [linked, setLinked] = useState(null)
  useEffect(() => {
    let live = true
    setLinked(null)
    const read = () => getJson(`linked?${qs({ id: rid })}`).then((d) => live && setLinked(d.linked), () => {})
    read()
    window.addEventListener('focus', read)
    const off = onShownAgain(read)
    return () => { live = false; window.removeEventListener('focus', read); off() }
  }, [rid])
  useEffect(() => {                                    // what went wrong goes by itself, or at a press
    if (!err || !msgs) return undefined
    const t = setTimeout(() => setErr(''), 8000)
    return () => clearTimeout(t)
  }, [err, msgs])
  const link = ({ linked: next }) => { setLinked(next); send('linked', 'PUT', { id: rid, linked: next }).catch((e) => setErr(tr('ml_failed', e.message))) }
  if (!msgs) return <p className={`rl-msg${err ? ' rl-bad' : ''}`}>{err || tr('ml_loading')}</p>
  if (!msgs.length) return <p className="rl-msg">{tr('ml_none')}</p>     // a tab kept from before, its mail since gone
  const cur = msgs.find((m) => m.id === sel) || msgs[msgs.length - 1]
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
  const writing = sel === 'draft' && !!draft
  const answer = async (mode) => { await onWrite(cur.id, mode); setSel('draft') }
  // the trail: one step a mail, oldest first, and last the answer being written; under the pointer it opens into names and days
  const trail = (msgs.length > 1 || draft) && (
          <nav className={`ml-trail${fly ? ' open' : ''}${fly?.position ? ' away' : ''}${fly && !!fly.position !== !!flip ? ' back' : ''}`} aria-label={tr('ml_trail')}
            onMouseLeave={() => { clearTimeout(flyT.current); setFly(null) }}
            onMouseEnter={e => {
              // opens only for a pointer that stays (150 ms), not one on its way across. Away from the mail, over the list;
              // fixed, so the pane's own clipping does not cut it. No room there: opens over the mail.
              // A pane docked left of the list (`flip`) has the trail on its right, and all of this mirrored.
              const r = e.currentTarget.getBoundingClientRect()
              clearTimeout(flyT.current)
              const room = flip ? window.innerWidth - r.left : r.right
              const side = flip ? { left: r.left, right: 'auto' } : { left: 'auto', right: window.innerWidth - r.right }
              flyT.current = setTimeout(() => setFly(room >= 280 ? { position: 'fixed', top: r.top, height: r.height, bottom: 'auto', ...side } : {}), 150)
            }}><div style={fly || undefined}>
            {msgs.map((m, i) => (
              <button key={m.id} type="button" className={`ml-step${!writing && m.id === cur.id ? ' on' : ''}${m.unread ? ' unread' : ''}`} aria-current={!writing && m.id === cur.id}
                onClick={() => setSel(m.id)}><b>{i + 1}{m.attach && <em className="ml-clip" title={tr('ml_files')}><KitIcon name="attach" size={IC_ROW} /></em>}</b><span><Person who={m.sender} plain /></span><i>{when(m.date)}</i></button>
            ))}
            {draft && (
              <button type="button" className={`ml-step${writing ? ' on' : ''}`} aria-current={writing} title={tr('ml_draft_step')}
                onClick={() => setSel('draft')}><b><KitIcon name="edit" size={IC_ROW} /></b><span>{tr('ml_draft_step')}</span><i /></button>
            )}
          </div></nav>
  )
  if (writing) return compose(trail, flip)       // the same title row and trail, the writing where the mail stood
  return (
    <div className={`ml-thread${flip ? ' ml-flip' : ''}${info ? '' : ' ml-bare'}${msgs.length === 1 ? ' ml-one' : ''}`}>
      {/* the info mark, standing where a note's ribbon does: filled, the details are shown */}
      <div className="ml-top">
        <button type="button" className={`ml-mark${info ? ' on' : ''}`} aria-pressed={info} aria-label={tr(info ? 'ml_info_on' : 'ml_info_off')}
          title={tr(info ? 'ml_info_on' : 'ml_info_off')} onClick={() => { localStorage.setItem('mail.info', info ? '' : '1'); setInfo(!info) }}>
          <KitIcon name="info" size={IC} weight={info ? 'fill' : 'regular'} />
        </button>
        <h2 className="ml-subject" title={at.subject || cur.subject || ''}>{at.subject || cur.subject || tr('ml_no_subject')}</h2>
        {/* all at the row's end: answering (the mail shown), then putting the conversation away, × and the bin */}
        <div className="ml-top-acts">
          {/* while the bin asks, only its two answers stand */}
          {!sure && <>
            {!solo && <ActGroup className="ml-answer" items={['reply', 'all', 'forward'].map((mode) => ({ icon: WRITE_ICON[mode], label: tr(`ml_tip_${mode}`), run: () => answer(mode) }))} />}
            <ActGroup disabled={busy} items={[
              box !== 'trash' && box !== 'junk' && inInbox && { icon: 'box-arrow-down', label: tr('ml_tip_archive'), run: () => act('archive', box === 'inbox') },
              !inInbox && { icon: 'tray-arrow-down', label: tr('ml_tip_inbox'), run: () => act('inbox', box === 'trash' || box === 'junk') },
              { icon: 'envelope-simple', label: tr('ml_tip_unread'), run: () => act('unread', true) },   // closes: a mail left open would be read again when drawn anew
            ].filter(Boolean)} />
            {!noLinks && <RackLinks fields={[]} rec={{ id: rid, linked: linked || [] }} patch={link} ctx={{ openRecord, openItem, say: setErr }}
              me={linked ? { id: rid, label: cur.subject || at.subject || tr('ml_no_subject') } : undefined} />}
            <IconButton icon="close" title={tr('ml_close')} onClick={onLeave} />
          </>}
          {box !== 'trash' && (sure
            ? <><button type="button" className="rl-btn rl-danger" disabled={busy} onClick={() => act('trash', true)}>{tr('ml_trash_yes')}</button>
              <button type="button" className="rl-btn" onClick={() => setSure(false)}>{tr('ml_send_back2')}</button></>
            : <IconButton icon="trash" className="rl-danger" title={tr('ml_tip_trash')} disabled={busy} onClick={() => setSure(true)} />)}
        </div>
      </div>
      {/* a line of its own under the title row: there it is not clipped, nor pushes the title away */}
      {err && <button type="button" className="ml-err" role="status" title={tr('ml_close')} onClick={() => setErr('')}>{err} ✕</button>}
      <div className="ml-main">
        {trail}
        {/* beside the trail, so it starts right under the title row */}
        <div className="ml-w-col">
          {/* the subject in full: the title row cuts a long one short */}
          <div className="ml-fold"><div><div className="rl-rec"><Label icon="note">{tr('ml_c_subject')}</Label><div className="rl-fv">{cur.subject || at.subject || tr('ml_no_subject')}</div></div></div></div>
          {box !== 'trash' && box !== 'junk' && (
            <div className="ml-fold"><div><div className="rl-rec"><Label icon="tagFill">{tr('ml_c_tags')}</Label><div className="rl-fv"><Tags msgs={msgs} colors={colors} onPut={tag} /></div></div></div></div>
          )}
          <Message key={cur.id} m={cur} n={msgs.indexOf(cur) + 1} of={msgs.length} one={msgs.length === 1 && !draft} />
        </div>
      </div>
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

// 'A <a@x>, b@y' -> one piece an address; a comma inside "quotes" or <> parts nothing
const pieces = (v) => (String(v || '').match(/(?:"[^"]*"|<[^<>]*>|[^,;])+/g) || []).map((x) => x.trim()).filter(Boolean)

/* An address line: each address a chip once it is finished (Enter, comma, Tab, or a pick from what is offered);
   what is still being typed stands in the box, and is part of the line already, so it is saved and sent. */
function People({ value, onChange, label, disabled }) {
  const [text, setText] = useState('')
  const [offers, setOffers] = useState([])
  const { doc, book } = usePeople()
  const [reg, setReg] = useState('')
  const all = pieces(value)
  const chips = text.trim() && all.at(-1) === text.trim() ? all.slice(0, -1) : all
  const put = (list) => onChange(list.join(', '))
  const type = (v) => {
    const got = pieces(v)
    if (/[,;]\s*$/.test(v) || got.length > 1) { setText(''); put([...chips, ...got]); return }
    setText(v); put(got.length ? [...chips, ...got] : chips)
  }
  useEffect(() => {
    const q = text.trim()
    if (!q) { setOffers([]); return undefined }
    let live = true
    const t = setTimeout(() => getJson(`addresses?${qs({ q })}`).then((r) => live && setOffers(r.addresses), () => {}), 150)
    return () => { live = false; clearTimeout(t) }
  }, [text])
  const need = text.trim().toLowerCase()
  const known = !need ? [] : [...book].filter(([k, p]) => `${k} ${p.name} ${p.label}`.toLowerCase().includes(need)).slice(0, 8)
    .map(([k, p]) => ({ value: !p.name ? p.email : `${/[^\p{L}\p{N}_ -]/u.test(p.name) ? `"${p.name.replace(/["\\]/g, '')}"` : p.name} <${p.email}>`, hint: `${p.label} ${k}` }))
  const options = [...known, ...offers.filter((o) => !known.some((x) => emailOf(x.value) === emailOf(o))).map((o) => ({ value: o, hint: personOf(o)?.label }))]
    .filter((o) => !chips.some((c) => emailOf(c) === emailOf(o.value)))
  return (
    <div className="ml-people" onClick={(e) => { if (e.target === e.currentTarget) e.currentTarget.querySelector('input')?.focus() }}
      onKeyDown={(e) => { if (e.key === 'Backspace' && !text && chips.length && !e.nativeEvent.isComposing) { e.preventDefault(); put(chips.slice(0, -1)) } }}>
      {chips.map((c, i) => (
        <span key={`${c}${i}`} className={(personOf(c) ? `rl-auth ml-auth${personOf(c).shared ? ' rl-shared' : ''}` : `ml-chip${c.includes('@') ? '' : ' bad'}`) + meClass([personOf(c) && { id: personOf(c).id }, emailOf(c)].filter(Boolean))} title={c}>{personOf(c) ? <button type="button" className="ml-name" onClick={() => openPerson(personOf(c))}>{nameOf(c)}<Nth p={personOf(c)} /></button> : nameOf(c)}
          {!disabled && doc && !personOf(c) && emailOf(c) && <button type="button" className="ml-reg-on" title={tr('ml_reg')} aria-label={tr('ml_reg')} onClick={() => setReg(c)}><KitIcon name="plus" size={IC} /></button>}
          {!disabled && <RackX aria-label={tr('ml_addr_off', c)} title={tr('ml_addr_off', c)} onClick={() => { setText(''); put(chips.filter((_, k) => k !== i)) }} />}</span>
      ))}
      <Combo className="ml-fill" aria-label={label} value={text} disabled={disabled} spellCheck={false}
        options={options} onChange={type} onPick={(v) => { setText(''); put([...chips, v]) }}
        onEnter={() => setText('')} onLeave={() => setText('')} />
      {reg && <Register who={reg} onDone={() => setReg('')} />}
    </div>
  )
}

// the answers written inside a conversation are kept under `in|<its tab>|<n>`, a mail in a tab of its own under the tab's id
const hostOf = (key) => (key.startsWith('in|') ? key.slice(3, key.lastIndexOf('|')) : key)
const inlineOf = (drafts, host) => Object.keys(drafts).find((k) => k.startsWith('in|') && hostOf(k) === host)
const without = (o, key) => Object.fromEntries(Object.entries(o).filter(([k]) => k !== key))

/** One mail being written. Its state (`d`) is kept by the page, so changing tabs or moving the
 *  tab to the other side loses nothing. Sending is two presses (the second names who it goes
 *  to and from where), then a wait in which it can be called back.
 *  ponytail: a draft lives in this page only; reload and it is gone. Keep drafts on the server
 *  (Gmail's Drafts) with stage 4. */
/* The body of a mail being written: the browser's own editing (bold, sizes, lists), no library.
   Filled once from the draft, then left to the typing. Pasting brings words only. */
const RICH = [['bold', null, 'B'], ['italic', null, 'I'], ['underline', null, 'U'], ['fontSize', '2', 'A−'], ['fontSize', '3', 'A'],
  ['fontSize', '5', 'A+'], ['insertUnorderedList', null, '•'], ['insertOrderedList', null, '1.'], ['removeFormat', null, '✕']]
const escapeText = (t) => String(t || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
// where the earlier mail starts (as compose() writes it): kept folded behind "…" until asked for
const QUOTE = /\n\n(?:-{10} 전달된 메일 -{10}\n|[^\n]*:\n> )/
function Rich({ html, text, onChange, auto, label }) {
  const box = useRef(null)
  const tail = useRef(null)
  if (tail.current === null) {
    const at = String(text || '').search(QUOTE)
    const t = at < 0 ? '' : text.slice(at)
    tail.current = !html || html.endsWith(escapeText(t)) ? t : ''
  }
  const [folded, setFolded] = useState(() => !!tail.current)
  useEffect(() => {
    const t = tail.current
    box.current.innerHTML = html ? html.slice(0, html.length - escapeText(t).length) : escapeText(String(text || '').slice(0, String(text || '').length - t.length))
    if (auto) box.current.focus()
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  const took = () => {
    const el = box.current
    // plain unless something was made to look different: then both go
    onChange({ text: el.innerText + tail.current, html: el.querySelector('b,strong,i,em,u,font,ul,ol') ? el.innerHTML + escapeText(tail.current) : '' })
  }
  const unfold = () => {
    box.current.insertAdjacentHTML('beforeend', escapeText(tail.current))
    tail.current = ''
    setFolded(false)
  }
  return (<>
    <div className="ml-rich-bar" role="toolbar">
      {RICH.map(([cmd, arg, face]) => (
        <button key={cmd + arg} type="button" className="rl-btn" title={tr(`ml_fmt_${cmd}${arg || ''}`)} aria-label={tr(`ml_fmt_${cmd}${arg || ''}`)}
          onMouseDown={(e) => e.preventDefault()} onClick={() => { document.execCommand(cmd, false, arg); took() }}>{face}</button>
      ))}
    </div>
    <div ref={box} className={`ml-w-text ml-rich${folded ? ' folded' : ''}`} contentEditable suppressContentEditableWarning role="textbox" aria-multiline="true" aria-label={label}
      onInput={took} onPaste={(e) => { e.preventDefault(); document.execCommand('insertText', false, e.clipboardData.getData('text/plain')) }}
      onDrop={(e) => e.preventDefault()} />
    {folded && <button type="button" className="ml-quote" title={tr('ml_quote_show')} aria-label={tr('ml_quote_show')} onClick={unfold}>⋯</button>}
  </>)
}

function Compose({ id, d, set, from, onClose, onLeave, guard, onChanged, inline, trail, flip }) {
  const pick = useRef(null)
  const [info, setInfo] = useState(() => localStorage.getItem('mail.write.info') !== '0')   // the fields: shown unless shut
  // what the mail starts with: empty, or the answer to / the passing on of another
  useEffect(() => {
    if (d.loaded) return
    if (d.did) {                               // a draft saved earlier
      // reloaded while it was going out (oid): keep watching it
      getJson(`drafts/${d.did}`).then((c) => {
        set({ files: [], keep: [], own: [], ...c, loaded: true, phase: d.oid ? 'wait' : 'edit' })
        api(`drafts/${d.did}/seen`, { method: 'POST' }).catch(() => {})      // opened by a person: an agent may send it
      },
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
  const body = () => ({ from: d.from, to: d.to, cc: d.cc, bcc: d.bcc, subject: d.subject, text: d.text, html: d.html, reply_to: d.reply_to,
    forward_of: d.forward_of, files: d.files, keep: d.keep, own: d.own, by: d.by })
  const unsaved = d.loaded && d.phase === 'edit' && (d.rev || 0) !== (d.savedRev || 0)
  const saving = useRef(null)     // one save at a time: two first saves would leave two drafts
  const gone = useRef(false)      // thrown away or closed: nothing more to keep
  const keepDraft = () => {
    const rev = d.rev || 0
    saving.current ||= send(`drafts/${d.did || 0}`, 'PUT', body()).then((r) => { set({ did: r.id, savedRev: rev }); onChanged(); return true },
      () => { set({ say: tr('ml_draft_failed') }); return false }).finally(() => { saving.current = null })
    return saving.current
  }
  // put out of sight (another step of the conversation, another tab) before the typing stopped: kept now
  const flush = useRef(null)
  flush.current = unsaved ? keepDraft : null
  // ...and one left while waiting to go is watched to its end, or its draft would stay after it was sent
  const away = useRef(null)
  away.current = d.phase === 'wait' ? () => {
    const { oid, did } = d
    const t = setInterval(() => getJson(`outbox/${oid}`).then((o) => {
      if (o.state === 'queued' || o.state === 'sending') return
      clearInterval(t)
      if (o.state === 'sent' && did) api(`drafts/${did}`, { method: 'DELETE' }).then(onChanged, () => {})
    }, () => clearInterval(t)), 2000)
  } : null
  useEffect(() => () => { if (!gone.current) flush.current?.(); away.current?.() }, [])
  const shut = async () => {
    if (d.phase === 'sent') { onClose(); return }
    if (!inline) { onLeave(); return }
    if (unsaved && !await keepDraft()) return
    gone.current = true; onClose()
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
      gone.current = true
      return true
    })
    return () => guard(id, null)
  })
  const drop = async () => {
    gone.current = true
    if (d.did) await api(`drafts/${d.did}`, { method: 'DELETE' }).catch(() => {})
    onChanged(); onClose()
  }
  const latest = useRef(null)      // reading a file takes a moment: added to what is there then
  latest.current = { own: d.own, rev: d.rev || 0 }
  const attach = async (files) => {
    try {
      const got = await Promise.all(files.map(async (f) => ({ name: f.name, type: f.type, size: f.size, data: await b64(f) })))
      set({ own: [...latest.current.own, ...got], rev: latest.current.rev + 1, sure: false, say: '' })
    } catch { set({ say: tr('ml_file_failed') }) }
  }
  const addFiles = (e) => { const files = [...e.target.files]; e.target.value = ''; attach(files) }
  // files dragged onto the body of a mail being written are attached to it
  const [over, setOver] = useState(false)
  const box = useRef(null)
  const [openFile, viewer] = useFiles((say) => set({ say }))
  useEffect(() => {
    if (d.phase !== 'edit') return undefined
    const files = (e) => [...(e.dataTransfer?.types || [])].includes('Files')
    const body = (e) => e.target.closest?.('.ml-rich')
    const mine = (e) => !!box.current?.contains(body(e))
    // a file let go anywhere but a body is not opened by the browser in place of the page
    const move = (e) => {
      if (!files(e)) return
      e.preventDefault()
      if (!body(e)) e.dataTransfer.dropEffect = 'none'
      setOver(mine(e))
    }
    const stop = (e) => { if (!e.relatedTarget) setOver(false) }
    const drop = (e) => {
      setOver(false)
      if (!files(e)) return
      e.preventDefault()
      if (mine(e)) attach([...e.dataTransfer.files])
    }
    const on = [['dragenter', move], ['dragover', move], ['dragleave', stop], ['dragend', stop], ['drop', drop]]
    on.forEach(([k, f]) => window.addEventListener(k, f))
    return () => on.forEach(([k, f]) => window.removeEventListener(k, f))
  }, [d.phase])   // eslint-disable-line react-hooks/exhaustive-deps
  if (!d.loaded) return <p className="rl-msg">{tr('ml_loading')}</p>
  if (d.phase === 'gone') return <p className="rl-msg rl-bad">{d.say}</p>
  const edit = d.phase === 'edit'
  const chg = (patch) => set({ ...patch, rev: (d.rev || 0) + 1, sure: false, say: '' })
  const put = (k) => (e) => chg({ [k]: e.target.value })
  // another sending address: its signature takes the old one's place (one edited by hand is left alone)
  const fromChange = async (from) => {
    const sigs = await getJson('signatures').catch(() => ({}))
    const block = (a) => (sigs[a] ? `\n\n-- \n${sigs[a]}` : '')
    const swap = (s, was, now) => {
      if (was) return s.replace(was, () => now)
      const at = s.search(QUOTE)
      return at < 0 ? s + now : s.slice(0, at) + now + s.slice(at)
    }
    const was = block(d.from), now = block(from)
    chg({ from, sigAt: (d.sigAt || 0) + 1, text: swap(d.text || '', was, now), html: d.html ? swap(d.html, escapeText(was), escapeText(now)) : '' })
  }
  // one press sends: the draft is kept first (a reload while it waits finds it), then it waits and can be called back
  const go = async () => {
    set({ say: '', busy: true })
    if (unsaved) await keepDraft()
    const r = await fetch(`${PORTAL_BASE}/api/send`, { method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ from: d.from, to: d.to, cc: d.cc, bcc: d.bcc, subject: d.subject, text: d.text, html: d.html, reply_to: d.reply_to,
        forward_of: d.forward_of, forward_files: d.keep, files: d.own.map(({ name, type, data }) => ({ name, type, data })) }) }).catch(() => null)
    const j = r ? await r.json().catch(() => ({})) : {}
    if (r && r.status === 202) set({ phase: 'wait', oid: j.id, left: j.wait, busy: false })
    else set({ phase: 'edit', busy: false, say: tr('ml_send_refused', j.detail || (r ? r.status : tr('ml_no_answer'))) })
  }
  const callBack = async () => {
    const r = await api(`outbox/${d.oid}`, { method: 'DELETE' }).then((x) => x.json(), () => ({}))
    if (r.cancelled) set({ phase: 'edit', say: tr('ml_send_cancelled') })
  }
  const people_ = (k, label, icon) => (<>
    <FoldLabel icon={icon} n={pieces(d[k]).length}>{label}</FoldLabel>
    <div className="rl-fv ml-full"><People label={label} value={d[k]} disabled={!edit} onChange={(v) => chg({ [k]: v })} /></div>
  </>)
  // the attached files stand with the details when they are shown, else under the text
  const filesRow = ((d.files || []).length > 0 || d.own.length > 0) && <><Label icon="attach">{tr('ml_files')}</Label><div className="rl-fv ml-files">
        {(d.files || []).map((f) => (
          <span key={`o${f.n}`} className="ml-w-file"><input type="checkbox" aria-label={f.name} disabled={!edit} checked={d.keep.includes(f.n)}
            onChange={(e) => chg({ keep: e.target.checked ? [...d.keep, f.n] : d.keep.filter((n) => n !== f.n) })} />
            <button type="button" className="ml-open" title={tr(viewType(f.name) ? 'ml_tip_open' : 'ml_download')} onClick={() => openFile(f.name, fromMail(d.forward_of, f.n))}>{f.name}</button> <i className="rl-hint">{size(f.size)}</i></span>
        ))}
        {d.own.map((f, i) => (
          <span key={`n${i}`} className="ml-w-file"><button type="button" className="ml-open" title={tr(viewType(f.name) ? 'ml_tip_open' : 'ml_download')} onClick={() => openFile(f.name, fromData(f.data))}>{f.name}</button> <i className="rl-hint">{size(f.size)}</i>
            {edit && <RackX aria-label={tr('ml_file_drop', f.name)} onClick={() => chg({ own: d.own.filter((_, k) => k !== i) })} />}</span>
        ))}
      </div></>
  return (
    <div ref={box} className={`ml-write${info ? '' : ' ml-bare'}${flip ? ' ml-flip' : ''}${over && edit ? ' ml-over' : ''}`}>
      {viewer}
      {/* the same title row as an open mail's: the info mark shows the fields, the buttons stand at its end */}
      <div className="ml-top">
        <button type="button" className={`ml-mark${info ? ' on' : ''}`} aria-pressed={info} aria-label={tr(info ? 'ml_info_on' : 'ml_info_off')}
          title={tr(info ? 'ml_info_on' : 'ml_info_off')} onClick={() => { localStorage.setItem('mail.write.info', info ? '0' : ''); setInfo(!info) }}>
          <KitIcon name="info" size={IC} weight={info ? 'fill' : 'regular'} />
        </button>
        <h2 className="ml-subject" title={d.subject || ''}>{d.subject || tr('ml_new')}</h2>
        <span className={`ml-w-say${d.say && d.phase !== 'sent' ? ' bad' : ''}`} role="status" title={d.say || ''}>
          {d.phase === 'wait' ? (d.going ? tr('ml_send_going') : tr('ml_send_wait', d.left ?? '')) : d.say || (edit && d.did && !unsaved ? tr('ml_draft_saved') : '')}
        </span>
        <div className="ml-top-acts">
          {d.phase === 'wait' && !d.going && <button type="button" className="rl-btn rl-danger" onClick={callBack}>{tr('ml_send_stop')}</button>}
          {edit && !d.sure && <IconButton icon="send" className="ml-send" title={tr('ml_tip_send')} disabled={d.busy || !people(d.to, d.cc, d.bcc)} onClick={go}>{tr('ml_send')}</IconButton>}
          {edit && !d.sure && <IconButton icon="attach" title={tr('ml_tip_file')} onClick={() => pick.current?.click()} />}
          {!d.sure && <RackLinks fields={[]} rec={{ id }} ctx={{}} />}
          {!d.sure && !(inline && d.phase === 'wait') && <IconButton icon="close" title={tr('ml_close')} onClick={shut} />}
          {edit && (d.sure
            ? <><button type="button" className="rl-btn rl-danger" onClick={drop}>{tr('ml_drop_yes')}</button>
              <button type="button" className="rl-btn" onClick={() => set({ sure: false })}>{tr('ml_send_back2')}</button></>
            : <IconButton icon="trash" className="rl-danger" title={tr('ml_tip_drop')} onClick={() => set({ sure: true })} />)}
        </div>
        <input ref={pick} type="file" multiple hidden onChange={addFiles} />
      </div>
      <div className="ml-main">
        {trail}
        <div className="ml-w-col">
      {!edit ? <>
        <div className="ml-fold"><div><div className="rl-rec">
          {[['send', 'ml_c_who', d.from], ['envelope-simple', 'ml_to', d.to], ['users', 'ml_cc', d.cc], ['eye', 'ml_bcc', d.bcc], ['note', 'ml_c_subject', d.subject]]
            .filter(([, k, v]) => v || k === 'ml_c_subject').map(([icon, k, v]) => (
              <Fragment key={k}><FoldLabel icon={icon} n={k === 'ml_c_subject' ? 0 : pieces(v).length}>{tr(k)}</FoldLabel><div className="rl-fv">{k === 'ml_c_subject' ? v || tr('ml_no_subject') : <People_ line={v} />}</div></Fragment>
            ))}
          {filesRow}
        </div></div></div>
        <div className="ml-w-text ml-w-sent">{d.text}</div>
      </> : <>
      <div className="ml-fold"><div><div className="rl-rec">
        <Label icon="send">{tr('ml_c_who')}</Label>
        <div className="rl-fv">
          <Select className="rl-in ml-from" aria-label={tr('ml_from')} value={d.from || ''} disabled={!edit} onChange={(e) => fromChange(e.target.value)}>
            {from.map((a) => <option key={a} value={a}>{a}</option>)}
          </Select>
        </div>
        {people_('to', tr('ml_to'), 'envelope-simple')}
        {people_('cc', tr('ml_cc'), 'users')}
        {people_('bcc', tr('ml_bcc'), 'eye')}
        <Label icon="note">{tr('ml_c_subject')}</Label>
        <div className="rl-fv ml-full"><input className="ml-fill" aria-label={tr('ml_c_subject')} value={d.subject || ''} disabled={!edit} onChange={put('subject')} spellCheck={false} autoComplete="off" /></div>
        {filesRow}
      </div></div></div>
      <Rich key={d.sigAt || 0} html={d.html} text={d.text} auto={inline} label={tr('ml_body')} onChange={chg} />
      </>}
      {filesRow && <div className="rl-rec ml-w-files">{filesRow}</div>}
        </div>
      </div>
    </div>
  )
}

// remote pictures are held back unless this is on; it is this browser's choice, and takes effect on the next mail opened
function ShowImages() {
  const [on, setOn] = useState(() => !!localStorage.getItem('mail.images'))
  const set = (v) => { setOn(v); if (v) localStorage.setItem('mail.images', '1'); else localStorage.removeItem('mail.images') }
  return (
    <RackField label={tr('ml_set_images')}>
      <RackSwitch value={on} onChange={set} label={tr('ml_set_images')} />
      <span className="rl-hint">{tr('ml_images_hint')}</span>
    </RackField>
  )
}

// whether an agent may send (mcp mail_send); the server holds the other limits
function McpSend() {
  const [is, setIs] = useState({})
  useEffect(() => { getJson('mcp-send').then(setIs, () => {}) }, [])
  const set = (patch) => send('mcp-send', 'PUT', patch).then(setIs, () => {})
  return (
    <>
      <RackField label={tr('ml_set_mcp_send')}>
        <RackSwitch value={!!is.on} onChange={(v) => set({ on: v })} label={tr('ml_set_mcp_send')} />
        <span className="rl-hint">{tr('ml_mcp_send_hint')}</span>
      </RackField>
      {is.on && (
        <RackField label={tr('ml_set_mcp_unattended')}>
          <RackSwitch value={!!is.unattended} onChange={(v) => set({ unattended: v })} label={tr('ml_set_mcp_unattended')} />
          <span className="rl-hint">{tr('ml_mcp_unattended_hint')}</span>
        </RackField>
      )}
    </>
  )
}

// a signature for each sending address, put under what is written (compose)
function Signatures({ addresses }) {
  const [was, setWas] = useState(null)
  const [got, setGot] = useState({})
  const [said, setSaid] = useState('')
  useEffect(() => { getJson('signatures').then((r) => { setWas(r); setGot(r) }, () => setSaid(tr('ml_loading'))) }, [])
  const dirty = !!was && addresses.some((a) => (got[a] || '') !== (was[a] || ''))
  const save = () => send('signatures', 'PUT', Object.fromEntries(addresses.map((a) => [a, got[a] || '']))).then(
    (r) => { setWas(r); setGot(r); setSaid('') }, (e) => setSaid(tr('ml_failed', e.message)))
  return (
    <SettingCard icon="note" title={tr('ml_sig_title')} dirty={dirty} onSave={save} said={said}>
      {addresses.map((a) => (
        <RackField key={a} label={a}>
          <textarea className="rl-in ml-sig" rows={4} disabled={!was} value={got[a] || ''} aria-label={`${tr('ml_sig_title')} ${a}`}
            onChange={(e) => setGot({ ...got, [a]: e.target.value })} />
        </RackField>
      ))}
    </SettingCard>
  )
}

// Settings, one card a subject (racklist settings.jsx): a switch is saved as pressed, what is typed by the floppy on the band.
function Settings({ me, onSaved }) {
  const [name, setName] = useState(me.manager || '')
  const [said, setSaid] = useState('')
  const save = async () => {
    try {
      await send('manager', 'PUT', { manager: name.trim() })
      setSaid(tr('ml_saved')); onSaved()
    } catch (e) { setSaid(tr('ml_failed', e.message)) }
  }
  const mails = Object.values(me.counts || {}).reduce((a, b) => a + b, 0)
  return (
    <div className="rl-settings">
      <SettingCard icon="gear-six" title={tr('ml_set_general')} dirty={name.trim() !== (me.manager || '')} onSave={save}
        onRevert={() => setName(me.manager || '')} said={said}>
        <RackField label={tr('ml_manager')}>
          <input className="rl-in" value={name} aria-label={tr('ml_manager')} spellCheck={false}
            onChange={(e) => { setName(e.target.value); setSaid('') }} onKeyDown={(e) => { if (e.key === 'Enter') save() }} />
          <span className="rl-hint">{tr('ml_manager_hint')}</span>
        </RackField>
        <ShowImages />
        <McpSend />
      </SettingCard>
      <Signatures addresses={me.addresses || []} />
      <TagColors colors={me.tagColors || {}} onSaved={onSaved} />
      <Accounts onSaved={onSaved} />
      <Inbound on={me.inbound} onSaved={onSaved} />
      <SettingCard icon="info" title={tr('rk_set_info')}>
        <McpRoute />
        <RackField label={tr('ml_set_mails')}><span className="rl-mono">{tr('ml_n', mails)}</span></RackField>
      </SettingCard>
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
    <SettingCard icon="download-simple" title={tr('ml_in_title')} said={sure ? tr('ml_in_sure') : said}>
      <RackField label={tr('ml_set_state')}><span className="rl-hint">{tr(on ? 'ml_in_on' : 'ml_in_off')}</span></RackField>
      <RackField label="INBOUND_URL"><input className="rl-in rl-wide" readOnly aria-label="INBOUND_URL" value={new URL(`${PORTAL_BASE}/api/inbound`, window.location.href).href} onFocus={(e) => e.target.select()} /></RackField>
      {key && <RackField label="INBOUND_KEY"><input className="rl-in rl-wide" readOnly aria-label="INBOUND_KEY" value={key} onFocus={(e) => e.target.select()} />
        <span className="rl-hint">{tr('ml_in_once')}</span></RackField>}
      <RackField label={tr('ml_set_key')}>
        <button type="button" className={`rl-btn${sure === 'POST' ? ' rl-warn' : ''}`} onClick={() => ask('POST')}>{tr(sure === 'POST' ? 'ml_in_new_yes' : on ? 'ml_in_new' : 'ml_in_make')}</button>
        {on && <button type="button" className={`rl-btn${sure === 'DELETE' ? ' rl-warn' : ''}`} onClick={() => ask('DELETE')}>{tr(sure === 'DELETE' ? 'ml_in_shut_yes' : 'ml_in_shut')}</button>}
        {sure && <button type="button" className="rl-btn" onClick={() => setSure('')}>{tr('ml_send_back2')}</button>}
      </RackField>
    </SettingCard>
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
    <SettingCard icon="tagFill" title={tr('ml_tc_title')} said={said} free={<>
      <div className="ml-set-row">
        {names.map((g) => <button key={g} type="button" className={`ml-tag ml-tag-pick${at === g ? ' on' : ''}`} aria-pressed={at === g} style={tagStyle(colors, g)} onClick={() => setAt(at === g ? '' : g)}>{g}</button>)}
      </div>
      {at && <div className="ml-set-row">
        <span className="rl-hint">{tr('ml_tc_for', at)}</span>
        {PALETTE.map((c) => <button key={c.join()} type="button" className="ml-tag ml-tag-pick" style={{ background: c[0], color: c[1], borderColor: c[0] }} aria-label={c.join(' ')} onClick={() => paint(c)}>Aa</button>)}
        <button type="button" className="rl-btn" onClick={() => paint(null)}>{tr('ml_tc_none')}</button>
      </div>}
    </>} />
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
    <SettingCard icon="users" title={tr('ml_ac_title')} free={<div className="ml-accts">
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
          <button type="button" className="rl-btn rl-big rl-go" onClick={() => save(i)}><KitIcon name="save" size={IC} />{tr('ml_save')}</button>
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
    </div>} />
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

// a number on an icon: two digits fit; past 99 only how many digits (E2 = hundreds). The exact one is in the tooltip.
const short = (n) => (n > 99 ? `E${String(n).length - 1}` : n)

// what each column is sorted and filtered by. `many`: the values a filter offers, when a cell holds several.
const nameList = (t) => String(t.recipients || '').split(',').map(nameOf).filter(Boolean)
const day = (t) => (t.date ? new Date(t.date).toLocaleDateString('sv-SE') : '')
const SORTERS = {
  date: Object.assign((t) => t.date || '', { shown: day }),
  who: (t) => (t.draft ? '' : nameOf(t.sender)),
  to: Object.assign((t) => nameList(t).join(', '), { many: nameList }),
  tags: Object.assign((t) => (t.tags || []).join(', '), { many: (t) => t.tags || [] }),
  subject: (t) => t.subject || '',
  info: Object.assign(() => '', { many: (t) => [t.fav && tr('ml_f_fav'), tr(t.unread ? 'ml_i_unread' : 'ml_i_read'), tr(t.solo ? 'ml_i_solo' : 'ml_i_group'),
    t.count > 1 && tr('ml_f_talk'), t.files > 0 && tr('ml_f_files')].filter(Boolean) }),
}
// the first column has no one value: its arrow up puts starred first, down unread first
const sortRows = (rows, sort) => (asSorts(sort).length ? [...rows].sort((a, b) => {
  for (const s of asSorts(sort)) {
    const key = s.dir > 0 ? 'fav' : 'unread'
    const r = s.k === 'info' ? !!b[key] - !!a[key] : bySome(SORTERS[s.k], s.dir)(a, b)
    if (r) return r
  }
  return 0
}) : rows)
const NOROWS = []

const COLS = [
  { k: 'chk', w: 26, min: 26, fix: true },
  { k: 'info', w: 118, min: 118 },
  { k: 'date', w: 104, min: 70 },
  { k: 'who', w: 130, min: 70 },
  { k: 'to', w: 130, min: 70 },
  { k: 'tags', w: 120, min: 50 },
  { k: 'subject', w: 520, min: 140 },
]

// 'account:thread', the id a conversation goes by outside this page
const split_ = (rid) => { const i = String(rid).indexOf(':'); return [String(rid).slice(0, i), String(rid).slice(i + 1)] }

/** ?solo=<id>: one conversation and nothing else, for another service to show in a tab. Answering is done in mail itself. */
export function Solo({ id }) {
  useMe()
  usePeople()
  const [me, setMe] = useState(null)
  const [bad, setBad] = useState('')
  useEffect(() => { getJson('me').then(setMe, (e) => setBad(tr('ml_failed', e.message))) }, [])
  const [account, thread] = split_(id)
  const at = useMemo(() => ({ account, thread }), [account, thread])
  const close = () => { if (window.parent !== window) window.parent.postMessage({ rackClose: { was: id } }, window.location.origin) }
  return (
    <div className="rl ml-solo" style={brandStyle()}>
      {bad ? <p className="rl-msg rl-bad">{bad}</p> : me && <Thread noLinks={me.further} at={at} box="all" solo colors={me.tagColors} onChanged={() => {}} onClose={close} onLeave={close} />}
    </div>
  )
}

/** A further mailbox, seen by the account that may name its owner (and nothing else of it). */
function Owner({ got }) {
  const [name, setName] = useState(got.owner)
  const [was, setWas] = useState(got.owner)
  const [said, setSaid] = useState('')
  const save = () => send('owner', 'PUT', { owner: name.trim() })
    .then((r) => { setWas(r.owner); setName(r.owner); setSaid(tr('ml_saved')) }, (e) => setSaid(tr('ml_failed', e.message)))
  return (
    <div className="rl" style={brandStyle()}>
      <div className="rl-settings">
        <SettingCard icon="user" title={`${tr('ml_owner')} · ${got.project}`} dirty={got.free && name.trim() !== was} onSave={save}
          onRevert={() => setName(was)} said={said}>
          <RackField label={tr('ml_owner')}>
            <input className="rl-in" value={name} disabled={!got.free} aria-label={tr('ml_owner')} spellCheck={false}
              onChange={(e) => { setName(e.target.value); setSaid('') }} onKeyDown={(e) => { if (e.key === 'Enter') save() }} />
            <span className="rl-hint">{tr(got.free ? 'ml_owner_hint' : 'ml_owner_fixed')}</span>
          </RackField>
        </SettingCard>
      </div>
    </div>
  )
}

export default function App() {
  useMe()
  usePeople()      // names in the list follow the authors list
  const [me, setMe] = useState(null)
  const [denied, setDenied] = useState('')
  const [naming, setNaming] = useState(null)      // {project, owner, free}: not ours to read, ours to hand out
  const [box, setBox] = useState('inbox')
  const [addr, setAddr] = useState('')
  const [typed, setTyped] = useState('')
  const [q, setQ] = useState('')
  const [list, setList] = useState(null)
  const [sort, setSort] = useState(() => { try { return asSorts(JSON.parse(localStorage.getItem('mail.sort'))).filter(Boolean) } catch { return [] } })
  const filter = useFacetFilter(list || NOROWS, SORTERS)
  useEffect(() => { try { localStorage.setItem('mail.sort', JSON.stringify(sort)) } catch { /* private mode */ } }, [sort])
  useEffect(() => { filter.clear() }, [box])   // eslint-disable-line react-hooks/exhaustive-deps
  const [more, setMore] = useState('')
  // Opened conversations are the rack's editor tabs. No storage key: a tab's name is a mail's
  // subject, and the browser's storage is shared by every service on this origin.
  // What is open stays open over a reload (as the other racks): the tabs by the frame, and for a
  // tab being written only where its text is — the saved draft's number, or what it answers.
  const panes = useEditorPanes('mail.panes')
  const split = usePaneSplit('mail.split')
  const [drafts, setDrafts] = useState(() => stored('mail.writes', {}))     // { tab id: the mail being written }
  const nth = useRef(Math.max(0, ...Object.keys(drafts).map((k) => +(k.match(/\d+$/)?.[0] || 0))))
  useEffect(() => {
    store('mail.writes', Object.fromEntries(Object.entries(drafts).filter(([k, d]) => d.phase !== 'sent' && panes.tabs.some((t) => t.id === hostOf(k)))
      .map(([k, d]) => [k, d.did ? { did: d.did, ...(d.phase === 'wait' && { oid: d.oid }) } : { mid: d.mid, mode: d.mode }])))
  }, [drafts, panes.tabs])
  useEffect(() => {          // a written tab with nothing behind it (sent before the reload) is closed
    panes.tabs.filter((t) => t.kind === 'write' && !drafts[t.id]).forEach((t) => panes.close(t.id))
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  // answering (or passing on) a mail that already has an unsent draft opens that draft, as Gmail does
  // `host`: the conversation's tab the answer is written in, under its mails; without it, a tab of its own
  const write = async (mid = 0, mode = 'new', host = '') => {
    if (mid) {
      const of = mode === 'forward' ? 'forward_of' : 'reply_to'
      const same = (d) => d && d.phase !== 'sent' && d.phase !== 'gone' && (d.loaded ? d[of] === mid : d.mid === mid && (d.mode === 'forward') === (mode === 'forward'))
      if (host && same(drafts[inlineOf(drafts, host)])) return
      const tab = panes.tabs.find((t) => same(drafts[t.id]))
      if (tab) { panes.open(tab); return }
      const kept = await getJson('drafts').then((r) => r.drafts.find((x) => x[of] === mid), () => null)
      if (host) {
        const key = `in|${host}|${nth.current += 1}`
        setDrafts((ds) => ({ ...without(ds, inlineOf(ds, host)), [key]: { mid, mode, ...(kept && { did: kept.id }) } }))
        return
      }
      if (kept) { openDraft({ draft: kept.id, subject: kept.subject }); return }
    }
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
    const held = Object.keys(drafts).find((k) => drafts[k].did === t.draft && panes.tabs.some((x) => x.id === hostOf(k)))
    if (held?.startsWith('in|')) { panes.open(panes.tabs.find((x) => x.id === hostOf(held))); return }
    const id = held || `draft:${t.draft}`
    setDrafts((ds) => (ds[id] ? ds : { ...ds, [id]: { did: t.draft } }))
    panes.open({ id, kind: 'write', label: t.subject || tr('ml_new') })
  }
  // a record of another service, in a tab beside (its own page for it alone); closing it goes back to `from`
  const openRecord = ({ svc, proj, id, label }, from) => serviceColor(svc).then((color) =>
    panes.open({ id: `rec:${svc}:${id}`, kind: 'frame', label, color, src: `/pp/${svc}/${proj}/?solo=${encodeURIComponent(id)}`, ...(from && { from }) }))
  opener.open = (link) => openRecord(link)
  // an authors editor closed: what it changed shows in the chips
  const editing = panes.tabs.filter((x) => String(x.id).startsWith('rec:authors:')).length
  useEffect(() => { loadPeople() }, [editing])
  const openMail = async (rid, from) => {
    const [account, thread] = split_(rid)
    const subject = await getJson(`thread?${qs({ account, thread, box: 'all' })}`).then((d) => d.messages.at(-1)?.subject, () => '')
    panes.open({ id: rid, label: subject || tr('ml_no_subject'), subject, account, thread, box: 'all', ...(from && { from }) })
  }
  useEffect(() => {          // #open=<id>: another service sends the person here
    const rid = takeOpenRequest()
    if (rid && !rid.startsWith('rec:')) openMail(rid)
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {          // what a solo page framed here asks for
    const take = (e) => {
      if (e.origin !== window.location.origin) return
      if (e.data?.rackOpen) openRecord(e.data.rackOpen)
      const was = e.data?.rackClose?.was
      const t = was && panes.tabs.find((x) => x.kind === 'frame' && new URLSearchParams(x.src.split('?')[1]).get('solo') === String(was))
      if (t) panes.close(t.id)
    }
    window.addEventListener('message', take)
    return () => window.removeEventListener('message', take)
  }, [panes])   // eslint-disable-line react-hooks/exhaustive-deps
  const again = useRef(null)
  const findRef = useRef(null)
  useFindKey(findRef)
  const [busy, setBusy] = useState(false)
  const [settings, setSettings] = useState(false)
  const stood = useRef(false)      // editors were showing when settings opened: back when it closes
  const widths = useColumnWidths('mail.cols3', COLS)
  const seq = useRef(0)
  const menu = useRackMenu()
  const groups = useMenuGroups()
  const barBox = useRef(null)
  const spread = useTabSpread(barBox, BOXES.length + (settings ? 1 : 0), settings ? 'settings' : box, true)
  // as the rack frame (racklist/list.js): editors on both sides share the room, the list steps out
  const showEdit = panes.showing
  const showList = !showEdit || (panes.cols.length < 2 && !panes.full)
  // as racklist service.jsx: the editors step aside; one asked for meanwhile (⌥3, a new mail) closes the settings
  const leaveSettings = () => { setSettings(false); if (stood.current) { stood.current = false; panes.setHidden(false) } }
  const toggleSettings = () => {
    if (settings) { leaveSettings(); return }
    stood.current = panes.showing; panes.setHidden(true); setSettings(true)
  }
  useEffect(() => { if (settings && panes.showing) { stood.current = false; setSettings(false) } }, [panes.showing])   // eslint-disable-line react-hooks/exhaustive-deps
  const pickTab = (b) => { if (b === 'settings') return; if (settings) leaveSettings(); setBox(b) }
  // the rack's keys (racklist/hooks.js, altkeys.jsx)
  useRackKeys({ onNew: () => write(), onClose: () => { const cur = panes.showing && panes.current(colInUse(panes)); if (cur) panes.leave(cur.id) } })
  const keySheet = useAltKeys({ panes, split, showList, tabs: [BOXES, box, pickTab], onMenu: () => menu.setOpen((m) => !m) })

  const loadMe = useCallback(() => getJson('me').then(setMe, (e) => {
    if (e.status !== 403) { setDenied(tr('ml_failed', e.message)); return }
    getJson('owner').then(setNaming, () => setDenied(tr('ml_denied')))
  }), [])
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
  useEffect(() => { keepAlive() }, [])
  useEffect(() => onShownAgain(() => { loadMe(); load('', true) }), [loadMe, load])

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

  const rows = sortRows(filter.live ? (list || []).filter(filter.passes) : list || [], sort)
  const idOf = (t) => (t.draft ? `draft:${t.draft}` : `${t.account}:${t.thread}`)
  const { picked, hit, all: allPicked, some: somePicked, toggleAll, clear: clearPicked } = useSelection(rows.map((t) => ({ id: idOf(t) })))
  const [bulkSure, setBulkSure] = useState(false)     // the bin was pressed once
  const [bulkSaid, setBulkSaid] = useState('')
  useEffect(() => { clearPicked(); setBulkSaid('') }, [box, addr, q, clearPicked])
  useEffect(() => { setBulkSure(false) }, [picked])
  // one thing done to every picked row (only those on screen)
  const bulk = async (action) => {
    const these = rows.filter((t) => picked.has(idOf(t)))
    setBusy(true); setBulkSure(false); setBulkSaid('')
    try {
      if (box === 'drafts') for (const t of these) await api(`drafts/${t.draft}`, { method: 'DELETE' })
      else await send('mark', 'POST', { action, threads: these.map((t) => ({ account: t.account, thread: t.thread })) })
      if (action === 'trash' || action === 'archive' || action === 'inbox') these.forEach((t) => { if (panes.tabs.some((x) => x.id === idOf(t))) panes.close(idOf(t)) })
      clearPicked()
    } catch (e) { setBulkSaid(tr('ml_mark_failed', e.message)) }
    setBusy(false)
    load('', true)
  }
  if (naming) return <Owner got={naming} />
  if (denied) return <p className="rl-msg rl-bad">{denied}</p>
  const cols = widths.sized(COLS, 4000).map((c) => ({ ...c, label: c.k === 'info' ? tr('ml_h_marks') : c.label || tr(`ml_c_${c.k}`) }))
  if (!me) return <RackSkeleton cols={cols} />
  const st = me.status || {}
  again.current = () => load('', true)        // after a change made here: no flash of 'loading'
  const shown = new Set(showEdit ? panes.cols.map((c) => panes.current(c)?.id) : [])
  const lay = paneLayout(panes, showList, showEdit)
  const ps = paneStyles(lay, split)
  const editorPane = (c, style) => {
    const etab = panes.current(c)
    const inl = etab && !etab.kind ? inlineOf(drafts, etab.id) : undefined
    const patch = (key) => (p) => setDrafts((ds) => (ds[key] ? { ...ds, [key]: { ...ds[key], ...p } } : ds))
    const drop = () => setDrafts((ds) => without(ds, inl))
    return (
      <div key={c} className="rl-pane rl-epane" data-col={c} tabIndex={-1} onMouseDown={() => { if (c !== FULL) panes.setCol(c) }} style={showEdit ? style : { display: 'none' }}>
        <RackPaneStrip panes={panes} col={c} name={(t) => (t.kind === 'write' ? drafts[t.id]?.subject : '')} />
        {etab && etab.kind === 'write' && drafts[etab.id] && (
          <div className="rl-edit" key={etab.id}>
            <Compose id={etab.id} d={drafts[etab.id]} from={me.addresses} guard={panes.guard} onClose={() => panes.close(etab.id)} onLeave={() => panes.leave(etab.id)} onChanged={() => again.current?.()}
              set={patch(etab.id)} />
          </div>
        )}
        {etab?.kind === 'frame' && <RackFrame key={etab.src} src={etab.src} label={etab.label} />}
        {etab && !etab.kind && <div className="rl-edit" key={etab.id}><Thread noLinks={me.further} openRecord={(l) => openRecord(l, etab.id)} openItem={(rid) => openMail(rid, etab.id)} at={etab} box={etab.box} active={c === FULL || c === colInUse(panes)} flip={c === LEFT} colors={me.tagColors} onWrite={(mid, mode) => write(mid, mode, etab.id)} onChanged={() => again.current?.()} onClose={() => panes.close(etab.id)} onLeave={() => panes.leave(etab.id)}
          draft={inl} compose={(trail, flip) => <Compose key={inl} id={inl} d={drafts[inl]} set={patch(inl)} inline trail={trail} flip={flip} from={me.addresses}
            guard={(_, fn) => panes.guard(etab.id, fn)} onClose={drop} onLeave={drop} onChanged={() => again.current?.()} />} /></div>}
      </div>
    )
  }
  const nPicked = rows.filter((t) => picked.has(idOf(t))).length
  const boxTabs = BOXES.map((b) => ({ id: b, label: tr(`ml_${b}`) }))
  const newBtn = <button type="button" className="rl-btn rl-new" title={tr('ml_tip_new')} onClick={() => write()}>{tr('ml_new_btn')}</button>
  const byAddr = box !== 'drafts'            // drafts are not kept by address
  // The rack frame (racklist service.jsx): title bar with the menu button and the boxes as tabs,
  // the menu column, the list beside what is open, and the foot with the status and the search.
  return (
    <div className="rl" style={brandStyle()}>
      <section className="rl-mod rl-mod-rail">
        <RackBar box={barBox} spread={spread} open={menu.open}
          menu={<RackMenu m={menu} label={tr('rk_menu')} lit={(!!addr && byAddr) || (panes.count > 0 && panes.hidden)} beside={<>
            <BarIcon icon="plus" title={tr('ml_new')} onClick={() => write()} />
            {filter.mode ? <BarIcon icon="check" title={tr('rk_filter_apply')} n={filter.total} onClick={filter.apply} />
              : <BarIcon icon="filter" title={tr(filter.on ? 'rk_filter_edit' : 'rk_filter_choose_hint')} lit={filter.on} n={filter.on ? filter.total : 0} onClick={filter.start} />}
            {(filter.mode || filter.on) && <BarIcon icon="x" title={tr('rk_filter_off')} onClick={filter.clear} />}
            {nPicked > 0 && !settings && <span className="ml-bulk">
              {box !== 'drafts' && <>
                {box === 'inbox' && <BarIcon icon="box-arrow-down" title={tr('ml_tip_archive')} disabled={busy} onClick={() => bulk('archive')} />}
                {(box === 'trash' || box === 'junk') && <BarIcon icon="tray-arrow-down" title={tr('ml_tip_inbox')} disabled={busy} onClick={() => bulk('inbox')} />}
                <BarIcon icon="envelope-open" title={tr('ml_tip_read')} disabled={busy} onClick={() => bulk('read')} />
                <BarIcon icon="envelope-simple" title={tr('ml_tip_unread')} disabled={busy} onClick={() => bulk('unread')} />
              </>}
              {box !== 'trash' && (bulkSure
                ? <><button type="button" className="rl-btn rl-danger" disabled={busy} onClick={() => bulk('trash')}>{tr(box === 'drafts' ? 'ml_drop_n' : 'ml_trash_n', nPicked)}</button>
                  <button type="button" className="rl-btn" onClick={() => setBulkSure(false)}>{tr('ml_send_back2')}</button></>
                : <BarIcon icon="trash" n={nPicked} title={tr(box === 'drafts' ? 'ml_tip_drop_n' : 'ml_tip_trash')} disabled={busy} onClick={() => setBulkSure(true)} />)}
            </span>}
          </>} />}
          tabs={<RackTabs tabs={settings ? [...boxTabs, { id: 'settings', label: tr('ml_settings') }] : boxTabs} active={settings ? 'settings' : box}
            fixed={BOXES} onPick={pickTab} onClose={leaveSettings} />} />
        <RackRail open={menu.open} groups={groups}>
          <MenuRow icon="gear-six" title={tr('rk_menu_service')}>
            {newBtn}
            <button type="button" className="rl-btn" disabled={busy} onClick={fetchNow}>{tr(busy ? 'ml_fetching' : 'ml_fetch')}</button>
            <button type="button" className="rl-btn" title={tr('rk_reload_service')} onClick={() => window.location.reload()}>{tr('rk_reload')}</button>
            <button type="button" className={`rl-btn${settings ? ' on' : ''}`} onClick={toggleSettings}>{tr('ml_settings')}</button>
          </MenuRow>
          {/* What the title bar has while this column is shut. */}
          <MenuRow icon="tabs" title={tr('rk_menu_tabs')}>
            <RackReopen panes={panes} closed={panes.closed.filter((c) => !panes.tabs.some((t) => t.id === c.tab.id))} />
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
          {settings && <Settings me={me} onSaved={loadMe} />}
          {showList && !settings && <div className={`rl-pane ml-list${showEdit ? ' has-open' : ''}`} style={ps.list}>
            {!list ? <RackSkeleton cols={cols} /> : <RackTable cols={cols} onDrag={widths.drag('')} sort={sort} onSort={(k) => setSort((s) => bumpSort(s, k))}
              facet={filter.tableFacet} lit={filter.lit}
              head={filter.mode ? null : { all: allPicked, some: somePicked, onAll: toggleAll }}>
              <FacetRows f={filter} />
              <FilteredRows f={filter}>
              {/* ponytail: sorts and filters the rows already here; a mail further down the box joins once it is loaded */}
              {rows.map((t, i) => (
                <RackRow key={`${t.account}:${t.thread}`} cols={cols} tone={{ date: 'dim' }}
                  className={`ml-row rl-hit${t.unread ? ' unread' : ''}${picked.has(idOf(t)) ? ' on' : ''}${shown.has(idOf(t)) ? ' rl-edited' : ''}`}
                  // as a rack table: a press picks (shift: the range), the right button opens
                  onClick={(e) => hit(i, e.shiftKey)}
                  onContextMenu={(e) => { e.preventDefault(); if (t.draft) openDraft(t); else panes.open({ id: idOf(t), label: t.subject || tr('ml_no_subject'), subject: t.subject, account: t.account, thread: t.thread, box }) }}
                  cell={{
                    chk: <input type="checkbox" checked={picked.has(idOf(t))} tabIndex={-1} readOnly aria-label={tr('rk_select_x', t.subject || tr('ml_no_subject'))} />,
                    // what the mail is, at a glance; each sign keeps its place, so they line up down the list
                    info: !t.draft && (
                      <span className="ml-info">
                        <button type="button" className={`ml-star${t.fav ? ' on' : ''}`} aria-pressed={!!t.fav} title={tr(t.fav ? 'ml_unfav' : 'ml_fav')}
                          onClick={(e) => { e.stopPropagation(); fav(t) }}><KitIcon name="star" size={IC_ROW} weight={t.fav ? 'fill' : undefined} /></button>
                        <i className={t.unread ? 'ml-new' : undefined} title={tr(t.unread ? 'ml_i_unread' : 'ml_i_read')}><KitIcon name={t.unread ? 'envelope' : 'envelope-open'} size={IC_ROW} weight={t.unread ? 'fill' : undefined} /></i>
                        <i title={tr(t.solo ? 'ml_i_solo' : 'ml_i_group') + (t.kind ? ` · ${tr(`ml_kind_${t.kind}`)}` : '')}><KitIcon name={t.solo ? 'user' : 'users'} size={IC_ROW} /></i>
                        <i className="ml-in" data-w={t.count > 2 ? String(short(t.count)).length : undefined} title={t.count > 1 ? tr('ml_n_tip', t.count) : undefined}>{t.count > 1 && <><KitIcon name="chats" size={IC_ROW + 4} />{t.count > 2 && <b>{short(t.count)}</b>}</>}</i>
                        <i className="ml-in" data-w={t.files > 1 ? String(short(t.files)).length : undefined} title={t.files > 0 ? tr('ml_i_files', t.files) : undefined}>{t.files > 0 && <><KitIcon name="attach" size={IC_ROW + 4} />{t.files > 1 && <b>{short(t.files)}</b>}</>}</i>
                      </span>
                    ),
                    who: t.draft ? '' : <Person who={t.sender} />,
                    to: <Short to={t.recipients} cc={t.cc} />,
                    tags: (t.tags || []).map((g) => <span key={g} className="ml-tag" style={tagStyle(me.tagColors, g)}>{g}</span>),
                    subject: <>{t.by && <i className="ml-count">[{t.by}] </i>}<span className="ml-subj">{t.subject || tr('ml_no_subject')}</span></>,
                    date: when(t.date),
                  }} />
              ))}
              </FilteredRows>
              {list && !list.length && <p className="rl-msg">{tr(q ? 'ml_no_match' : 'ml_none')}</p>}
              {list && more && <p className="rl-msg"><button type="button" className="rl-btn" onClick={() => load(more)}>{tr('ml_more')}</button></p>}
            </RackTable>}
          </div>}
          {ps.after && <div {...ps.after} />}
          {lay.right.map((c) => editorPane(c, ps.right))}
        </div>
        <footer className="rl-foot">
          <FootFind inputRef={findRef} value={filter.mode ? filter.find : typed} onChange={filter.mode ? filter.setFind : setTyped} hint={tr('ml_search')} />
          <span className="rl-foot-note rl-foot-who" role="status">
            <span className="rl-foot-name">{tr('ml_title')}</span>
            {' · '}{st.error ? tr('ml_error', st.error) : st.at ? tr('ml_last', when(st.at, true)) : tr('ml_never')}
          </span>
          <span className="rl-sp" />
          <span className="rl-mono">{rows.length ? tr('rk_n_rows', rows.length) : ''}</span>
        </footer>
      </section>
      {keySheet}
    </div>
  )
}
