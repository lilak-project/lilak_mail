// A mail written smaller than the portal's own type is drawn larger. Only the drawn frame changes
// (same origin, no scripts in it); the mail as kept is untouched. Judged by the size MOST of its
// letters have, so a small footer does not blow up an ordinary mail.
export function fitText(frame, base = 15, most = 1.6) {
  const doc = frame.contentDocument
  if (!doc?.body) return
  const win = frame.contentWindow
  const walk = doc.createTreeWalker(doc.body, 4 /* text */)
  const letters = new Map()
  for (let t = walk.nextNode(); t; t = walk.nextNode()) {
    const n = t.data.trim().length
    const el = t.parentElement
    if (!n || el.tagName === 'STYLE' || !el.getClientRects().length) continue
    const size = parseFloat(win.getComputedStyle(el).fontSize)
    if (size >= 6) letters.set(size, (letters.get(size) || 0) + n)      // 1px preheaders are not text
  }
  const [main] = [...letters].sort((a, b) => b[1] - a[1])[0] || []
  if (main && main < base) doc.body.style.zoom = Math.min(base / main, most)
}
