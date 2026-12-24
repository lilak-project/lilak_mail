// Cloudflare Email Worker: hands each mail that arrives for the domain to the mail service, whole.
// Set on the Worker: INBOUND_URL (text, https://<portal>/pp/mail/mail/api/inbound) and
// INBOUND_KEY (secret, made on the mail service's settings screen).
// A refusal or an unreachable service throws, so Cloudflare answers the sending server with a
// temporary error and that server tries again later: a mail is late, not lost.
export default {
  async email(message, env) {
    const r = await fetch(env.INBOUND_URL, {
      method: 'POST',
      headers: { Authorization: `Bearer ${env.INBOUND_KEY}`, 'Content-Type': 'message/rfc822', 'X-Rcpt': message.to },
      body: await new Response(message.raw).arrayBuffer(),
    })
    if (!r.ok) throw new Error(`mail service answered ${r.status}`)
  },
}
