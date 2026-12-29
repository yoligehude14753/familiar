// v0.6.4.1 regressions: loopback origin identity across localhost / [::1] / 127.0.0.1, and
// exact .deb vs AppImage OTA channel identity (platform=linux-deb vs platform=linux).
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { existsSync, mkdtempSync, readdirSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import { test } from 'node:test'
import {
  buildRequestHeaders, isConfiguredLocalCore, isLoopbackUrl, sameLoopbackOrigin, sameOrigin as sameCoreOrigin,
} from '../dist/transport/route.js'
import { sameOrigin } from '../dist/navigation.js'
import { SOLO_URL, isLocalCoreUrl } from '../dist/local-core.js'
import { Updater } from '../dist/update.js'

const LOCAL = 'http://127.0.0.1:18810'
const LOCAL_HEADERS = () => ({ 'X-Pam-Local': 'local-token' })

test('native origins share only the three exact loopback aliases, scheme and effective port', () => {
  for (const host of ['localhost', '127.0.0.1', '[::1]']) {
    const url = `http://${host}:18810/v1/a`
    assert.equal(sameCoreOrigin(url, LOCAL), true)
    assert.equal(sameCoreOrigin(LOCAL, url), true)
  }
  assert.equal(sameCoreOrigin('https://LOCALHOST/a', 'https://[::1]:443/b'), true)
  for (const url of [
    'https://localhost:18810', 'http://[::1]:18811', 'http://127.0.0.2:18810', 'http://127.1:18810',
    'http://localhost.example:18810', 'http://localhost@elsewhere.example:18810',
    'http://elsewhere.example@localhost:18810', 'http://[::ffff:127.0.0.1]:18810', 'not a URL',
  ]) {
    assert.equal(sameCoreOrigin(url, LOCAL), false, url)
    assert.equal(sameLoopbackOrigin(url, LOCAL), false, url)
    assert.deepEqual(buildRequestHeaders({
      url, sessionBase: LOCAL, localCoreUrl: LOCAL, accessToken: 'tok', localCoreHeaders: LOCAL_HEADERS,
    }), {}, url)
  }
  assert.equal(sameCoreOrigin('https://a.example/a', 'https://a.example/b'), true)
  assert.equal(sameCoreOrigin('https://a.example', 'https://b.example'), false)
})

test('sameLoopbackOrigin: localhost / [::1] / 127.0.0.1 match on equal protocol + effective port; sameOrigin stays strict', () => {
  assert.equal(sameLoopbackOrigin('http://localhost:18810/v1/a', 'http://127.0.0.1:18810/v1/b'), true)
  assert.equal(sameLoopbackOrigin('http://[::1]:18810/v1/a', 'http://127.0.0.1:18810/v1/b'), true)
  assert.equal(sameLoopbackOrigin('http://localhost:18810/v1/a', 'http://[::1]:18810/v1/b'), true)
  // default effective ports
  assert.equal(sameLoopbackOrigin('http://localhost/v1/a', 'http://127.0.0.1:80/v1/b'), true)
  assert.equal(sameLoopbackOrigin('https://[::1]/v1/a', 'https://127.0.0.1:443/v1/b'), true)
  // never across ports / protocols / non-loopback hosts
  assert.equal(sameLoopbackOrigin('http://localhost:18811/v1/a', 'http://127.0.0.1:18810/v1/b'), false)
  assert.equal(sameLoopbackOrigin('https://localhost:18810/v1/a', 'http://127.0.0.1:18810/v1/b'), false)
  assert.equal(sameLoopbackOrigin('https://evil.example/v1/a', 'http://127.0.0.1:18810/v1/b'), false)
  assert.equal(sameLoopbackOrigin('http://127.0.0.1.evil.example:18810/v1/a', 'http://127.0.0.1:18810/v1/b'), false)
  assert.equal(isLoopbackUrl('http://127.0.0.1.evil.example:18810'), false)
  // sameOrigin (navigation) stays strict and does not equate loopback aliases
  assert.equal(sameOrigin('http://localhost:18810/v1/a', 'http://127.0.0.1:18810/v1/b'), false)
  assert.equal(sameLoopbackOrigin('https://core.example', 'https://core.example'), false, 'remote origins are never loopback')
  assert.equal(sameLoopbackOrigin('https://core.example/a', 'https://core.example/b'), false, 'same remote origin is not a loopback origin')
})

test('isLocalCoreUrl: localhost, [::1] and 127.0.0.1 on the local Core port all count; other port/protocol/remote do not', () => {
  assert.equal(isLocalCoreUrl(SOLO_URL), true)
  assert.equal(isLocalCoreUrl(SOLO_URL.replace('127.0.0.1', 'localhost')), true)
  assert.equal(isLocalCoreUrl(SOLO_URL.replace('127.0.0.1', '[::1]')), true)
  assert.equal(isLocalCoreUrl(SOLO_URL.replace('http:', 'https:')), false)
  assert.equal(isLocalCoreUrl(SOLO_URL.replace(/:\d+$/, ':18811')), false)
  assert.equal(isLocalCoreUrl('https://evil.example/'), false)
  assert.equal(isLocalCoreUrl(null), false)
})

test('isConfiguredLocalCore matches loopback aliases of the configured local Core and rejects other ports/remote hosts', () => {
  for (const url of [
    `${LOCAL}/v1/auth/login`,
    'http://localhost:18810/v1/auth/login',
    'http://[::1]:18810/v1/auth/login',
  ]) {
    assert.equal(isConfiguredLocalCore(url, 'https://entry.example', LOCAL), true, url)
  }
  assert.equal(isConfiguredLocalCore('http://localhost:18811/v1/auth/login', 'https://entry.example', LOCAL), false)
  assert.equal(isConfiguredLocalCore('https://localhost:18810/v1/auth/login', 'https://entry.example', LOCAL), false)
  assert.equal(isConfiguredLocalCore('https://evil.example/v1/auth/login', 'https://entry.example', LOCAL), false)
  // without an explicit localCoreUrl, a loopback session base also matches its aliases
  assert.equal(isConfiguredLocalCore('http://[::1]:18810/v1/auth/login', LOCAL), true)
  assert.equal(isConfiguredLocalCore('http://[::1]:18811/v1/auth/login', LOCAL), false)
})

test('buildRequestHeaders injects X-Pam-Local + Authorization for loopback aliases, never for other ports or remote hosts', () => {
  for (const url of [
    `${LOCAL}/v1/auth/login`,
    'http://localhost:18810/v1/auth/login',
    'http://[::1]:18810/v1/auth/login',
  ]) {
    const h = buildRequestHeaders({
      url, sessionBase: 'https://entry.example', accessToken: 'tok', localCoreUrl: LOCAL, localCoreHeaders: LOCAL_HEADERS,
    })
    assert.equal(h.Authorization, 'Bearer tok', url)
    assert.equal(h['X-Pam-Local'], 'local-token', url)
  }
  for (const url of [
    'http://localhost:18811/v1/auth/login',
    'http://[::1]:18811/v1/auth/login',
    'https://evil.example/v1/auth/login',
  ]) {
    const h = buildRequestHeaders({
      url, sessionBase: 'https://entry.example', accessToken: 'tok', localCoreUrl: LOCAL, localCoreHeaders: LOCAL_HEADERS,
    })
    assert.equal(h.Authorization, undefined, url)
    assert.equal(h['X-Pam-Local'], undefined, url)
  }
  // Remote same-origin still gets its own bearer token, but never the local Core token.
  const remote = buildRequestHeaders({
    url: 'https://entry.example/v1/auth/login', sessionBase: 'https://entry.example', accessToken: 'tok',
    localCoreUrl: LOCAL, localCoreHeaders: LOCAL_HEADERS,
  })
  assert.equal(remote.Authorization, 'Bearer tok')
  assert.equal(remote['X-Pam-Local'], undefined)
})

test('linux-deb Updater.check asks platform=linux-deb, downloads Familiar-600.deb and rejects an AppImage manifest', async () => {
  const body = Buffer.from('fake deb payload')
  const sha = createHash('sha256').update(body).digest('hex')
  const asked = []
  const fetch = async (url) => {
    asked.push(url)
    return url.includes('/manifest')
      ? new Response(JSON.stringify({
        version: '0.6.0+600', build: 600, url: 'https://ota.example/v1/app/linux-zh.deb', sha256: sha, size: body.length,
      }))
      : new Response(body)
  }
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-v0641-deb-'))
  const u = new Updater({ dir, build: 599, locale: 'zh', platform: 'linux-deb', fetch })
  assert.deepEqual(await u.check('https://e.example/'), { state: 'ready', version: '0.6.0' })
  assert.equal(asked[0], 'https://e.example/v1/app/manifest?platform=linux-deb&channel=zh')
  assert.equal(asked[1], 'https://ota.example/v1/app/linux-zh.deb')
  assert.deepEqual(readdirSync(dir), ['Familiar-600.deb'])
  assert.deepEqual(readFileSync(u.ready.file), body)

  // A manifest pointing at an AppImage must not be accepted by the .deb channel.
  const wrongDir = mkdtempSync(path.join(tmpdir(), 'familiar-v0641-deb-wrong-'))
  const wrong = new Updater({
    dir: wrongDir, build: 599, locale: 'zh', platform: 'linux-deb',
    fetch: async (url) => {
      assert.match(url, /manifest\?platform=linux-deb&channel=zh/)
      return new Response(JSON.stringify({
        version: '0.6.0+600', build: 600, url: 'https://ota.example/v1/app/linux-zh.AppImage', sha256: sha, size: body.length,
      }))
    },
  })
  assert.deepEqual(await wrong.check('https://e.example/'), { state: 'latest' })
  assert.equal(existsSync(path.join(wrongDir, 'Familiar-600.AppImage')), false)
  assert.equal(existsSync(path.join(wrongDir, 'Familiar-600.deb')), false)
})
