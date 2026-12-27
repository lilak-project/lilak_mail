/* Who an address belongs to, from the authors list this mailbox's share set reads.
   Read in the page: nothing of a mail goes to authors. It is written only when a person presses register. */
import { useEffect, useSyncExternalStore } from 'react'
import { PORTAL_SERVICE, authHeaders, linkProject, newId } from 'racklist/portal.js'

export const emailOf = (who) => (String(who || '').match(/[^\s<>,;"']+@[^\s<>,;"']+/g)?.at(-1) || '').toLowerCase()
const korOf = (a) => `${(a.korFamily || '').trim()}${(a.korGiven || '').trim()}`
const engOf = (a) => [a.engFirst, a.engMiddle, a.engLast].filter(Boolean).join(' ')

/** address → { label: '별명 (소속)', name: what may stand in a mail's header (never the nickname) } */
export function bookOf(doc) {
  const affs = new Map((doc?.affiliations || []).map((x) => [x.id, x.name]))
  const book = new Map()
  for (const a of doc?.authors || []) {
    const shared = a.kind === 'shared'
    const name = korOf(a) || engOf(a)
    const now = (a.affiliations || []).find((x) => x.tag && x.current !== false)
    const affil = now ? affs.get(now.tag) || '' : ''
    const short = String(a.nick || '').trim() || name
    const own = a.emailNicks || {}      // a nickname of one address stands for the person's, and needs no number
    // nth: which of this person's addresses it is, as authors lists them; 0 when there is only one
    const all = (a.emails || []).filter(emailOf)
    if (emailOf(a.repEmail) && !all.some((e) => emailOf(e) === emailOf(a.repEmail))) all.push(a.repEmail)
    all.forEach((e, i) => {
      const key = emailOf(e)
      const mine = String(own[key] || '').trim()
      const shown = mine || short
      if (shown && !book.has(key)) book.set(key, { id: a.id, label: affil ? `${shown} (${affil})` : shown, name, shared, email: String(e).trim(), nth: !mine && all.length > 1 ? i + 1 : 0 })
    })
  }
  return book
}

export function splitName(text) {
  const t = String(text || '').trim()
  const ko = t.replace(/\s+/g, '')
  if (/^[가-힣]{2,5}$/.test(ko)) return { korFamily: ko.slice(0, 1), korGiven: ko.slice(1) }   // ponytail: 남궁·선우 are fixed by hand in authors
  const [last, rest] = t.split(/\s*,\s*/)
  const w = rest ? [...rest.split(/\s+/), last] : t.split(/\s+/)
  return { engFirst: w.length > 1 ? w[0] : '', engMiddle: w.slice(1, -1).join(' '), engLast: w.at(-1) || '' }
}
export const namesakes = (doc, name, shared) => {
  const k = String(name || '').replace(/\s+/g, '').toLowerCase()
  return k ? (doc?.authors || []).filter((a) => [korOf(a), engOf(a), shared ? a.nick || '' : ''].some((n) => n.replace(/\s+/g, '').toLowerCase() === k)) : []
}

/** The records to PUT: the address added to the ONE person of that name, or a new person. */
export function withPerson(doc, { email, name, nick, affil, kind }) {
  const affiliations = [...(doc.affiliations || [])]
  let tag = ''
  if (affil.trim()) {
    const had = affiliations.find((x) => String(x.name || '').toLowerCase() === affil.trim().toLowerCase())
    tag = had ? had.id : newId()
    if (!had) affiliations.push({ id: tag, name: affil.trim(), shortName: affil.trim() })
  }
  const shared = kind === 'shared'
  const same = namesakes(doc, name, shared)
  const one = same.length === 1 ? same[0] : null
  const base = one || { id: newId(), ...(shared ? { kind, nick: name.trim() } : splitName(name)), emails: [], affiliations: [], groups: [] }
  const made = { ...base, emails: [...(base.emails || []), email], repEmail: base.repEmail || email }
  if (nick.trim()) made.nick = nick.trim()
  if (tag && !(made.affiliations || []).some((x) => x.tag === tag)) made.affiliations = [...(made.affiliations || []), { tag, current: true }]
  return { affiliations, authors: one ? doc.authors.map((a) => (a === one ? made : a)) : [...(doc.authors || []), made] }
}

// ---- the list as this page holds it
let held = { doc: null, book: new Map() }
const heard = new Set()
// mail shares no tags, so the portal names its set's projects in `linkset`, not `links`
const project = () => PORTAL_SERVICE.linkset?.authors || linkProject('authors')
const url = () => { const p = project(); return p ? `/pp/authors/${p}/api/data` : '' }
const keep = (doc) => { held = { doc, book: bookOf(doc) }; heard.forEach((f) => f()) }
export async function loadPeople() {
  if (!url()) return
  // no authors, or not ours to read: addresses stay as they are
  const r = await fetch(url(), { headers: authHeaders() }).catch(() => null)
  if (r?.ok) keep(await r.json())
}
export const usePeople = () => {
  useEffect(() => { loadPeople() }, [])
  return useSyncExternalStore((f) => { heard.add(f); return () => heard.delete(f) }, () => held)
}
// Pressing a chip opens the person's editor: beside, in the page that has tabs; a framed page asks the one holding it.
export const opener = { open: (link) => window.parent !== window && window.parent.postMessage({ rackOpen: link }, window.location.origin) }
export const openPerson = (p) => opener.open({ svc: 'authors', proj: project(), id: p.id, label: p.label })
export const personOf = (who) => held.book.get(emailOf(who))

export async function register(entry) {
  await loadPeople()                  // as it stands now; the store merges what is changed meanwhile
  const { doc } = held
  if (!doc) throw new Error('authors')
  const r = await fetch(url(), { method: 'PUT', headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ baseVersion: doc.version, ...withPerson(doc, entry) }) })
  if (!r.ok) throw new Error(`authors → ${r.status}`)
  await loadPeople()
}
