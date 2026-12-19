import { waitUntil } from '@vercel/functions'

export default function handler(request, response) {
  response.setHeader('Cache-Control', 'no-store')
  if (!['GET', 'HEAD'].includes(request.method)) {
    response.setHeader('Allow', 'GET, HEAD')
    return response.status(405).end()
  }
  const secret = process.env.CRON_SECRET
  const origin = process.env.MYGLICO_ANALYTICS_ORIGIN
  const database = process.env.MYGLICO_DATABASE_URL || ''
  const encryptionKey = process.env.MYGLICO_ENCRYPTION_KEY_V1 || ''
  const lookupKey = process.env.MYGLICO_LOOKUP_HMAC_KEY || ''
  if (!secret || !origin || !database.startsWith('mysql') ||
      !/^[a-f\d]{64}$/i.test(encryptionKey) || !/^[a-f\d]{64}$/i.test(lookupKey)) {
    return response.status(503).json({ status: 'unavailable' })
  }
  // Keep the invocation alive after responding. The Python worker owns the
  // database lock, cooldown, retries and bounded processing budget.
  waitUntil(fetch(new URL('/api/run', origin), {
    method: 'POST',
    headers: { Authorization: `Bearer ${secret}` },
    signal: AbortSignal.timeout(280_000),
  }).then(async result => {
    if (!result.ok) {
      console.error('Analytics dispatch failed', result.status)
      return
    }
    const summary = await result.json()
    console.log('Analytics dispatch', JSON.stringify(summary))
  }).catch(() => console.error('Analytics dispatch unavailable')))
  return response.status(200).json({ status: 'ok', analysis: 'scheduled' })
}
