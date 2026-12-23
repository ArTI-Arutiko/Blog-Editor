// A single Editor preview. Run with the trusted blog root as cwd.
// Input travels over the parent's pipe, never through a writable HTTP endpoint.
import { createServer } from 'node:http'
import { createRequire } from 'node:module'
import { randomBytes, createHash } from 'node:crypto'
import { readFileSync, realpathSync, createReadStream, statSync } from 'node:fs'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { createInterface } from 'node:readline'

const root = process.cwd()
const appName = (process.env.EDITOR_DISPLAY_NAME || 'Editor')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
const require = createRequire(path.join(root, 'package.json'))
const moduleURL = name => pathToFileURL(require.resolve(name)).href
const source = file => readFileSync(file, 'utf8')
const token = () => randomBytes(24).toString('hex')
const route = '/' + token() + '/'
const send = message => process.stdout.write(JSON.stringify(message) + '\n')
const shortError = err => String(err?.message || err).slice(0, 360)
const mime = {'.png':'image/png', '.jpeg':'image/jpeg', '.jpg':'image/jpeg',
    '.gif':'image/gif', '.svg':'image/svg+xml', '.webp':'image/webp', '.bmp':'image/bmp',
    '.avif':'image/avif', '.ico':'image/x-icon', '.apng':'image/apng'}

function articleTemplate() {
    // Keep the site's real article markup and scoped styles. Leave out live comments,
    // navigation widgets, analytics, and scripts that require the full public site.
    const layout = source('src/layouts/WPs/WPSlug.astro')
    const hero = source('src/components/WPs/Shared/Article/Hero.astro')
    const part = (text, pattern) => {
        const found = text.match(pattern)
        if (!found) throw Error('博客的文章布局已变化，请检查 WPSlug.astro 和 Hero.astro。')
        return found[0]
    }
    const article = part(layout, /<article class="article-area"[\s\S]*?<\/article>/).replace(/<Cmt\s*\/>/g, '')
    const header = part(hero, /<header\s[\s\S]*?<\/header>/)
        .replace(/<div class="hero-breadcrumb">[\s\S]*?<\/div>/, '')
        .replace(/<C\s[^>]*\/>/g, '')
    return `---
const { data, topHeadings, shrinkOffset } = Astro.props
const background = { variants: [], aspect: 1 }
---
<div class="mask" id="mask"><div class="hero-clip">${header}</div></div>
<div class="main-area" id="main-area">${article}</div>
${part(hero, /<style>[\s\S]*?<\/style>/)}
${part(layout, /<style>[\s\S]*?<\/style>/)}`
}

async function renderer() {
    const [{ default: config }, { satteri }, { transform }, { experimental_AstroContainer }] =
        await Promise.all([import(pathToFileURL('astro.config.mjs')),
            import(moduleURL('@astrojs/markdown-satteri')), import(moduleURL('@astrojs/compiler-rs')),
            import(moduleURL('astro/container'))])
    const { parse } = require('node-html-parser')
    config.root = pathToFileURL(root + path.sep)
    config.base ??= '/'
    config.markdown ??= {}
    const processor = config.markdown.processor ??= satteri()
    const plugins = []
    for (const integration of config.integrations ?? []) {
        if (integration.name !== 'astro-expressive-code') continue
        await integration.hooks['astro:config:setup']({
            command:'dev', config, logger:console, addWatchFile() {},
            updateConfig({ vite, markdown }) {
                Object.assign(config.markdown, markdown)
                plugins.push(...(vite?.plugins ?? []).flat(Infinity))
            }
        })
    }
    const markdown = await processor.createRenderer(config.markdown)
    const container = await experimental_AstroContainer.create()
    const styles = new Set([source('src/styles/global.css')])
    async function compile(filename, text) {
        // Input is exclusively project .astro source, never a Markdown draft.
        const compiled = transform(text, { filename, internalURL:'astro/compiler-runtime',
            resultScopedSlot:true, resolvePath: name => name })
        for (const css of compiled.css) styles.add(css)
        const code = compiled.code.replace(/^import "[^"]+\?astro[^"]*";/gm, '')
            .replace(/from "([^"]+)";/g, (_, name) => 'from "' + moduleURL(name) + '";')
        return (await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'))).default
    }
    const article = await compile('src/layouts/WPs/WPSlug.astro', articleTemplate())
    const dirPath = 'src/components/WPs/Shared/Article/DirJoiner.astro'
    const joiner = await compile(dirPath, source(dirPath))
    return async ({ body, file, data, staged }) => {
        const files = new Map()
        const known = new Map()
        const image = (name, filename) => {
            if (known.has(name)) return known.get(name)
            const type = mime[path.extname(name).toLowerCase()]
            if (!type) return ''
            const version = statSync(filename)
            const digest = createHash('sha256').update(filename + ':' + version.size + ':' + version.mtimeMs)
            const url = route + 'image/' + digest.digest('hex')
            files.set(url, { filename, type })
            known.set(name, url)
            return url
        }
        function picture(src) {
            if (/^data:image\//i.test(src)) return src
            if (!src.startsWith('/') || src.startsWith('//')) return ''
            try {
                const relative = decodeURIComponent(src.split(/[?#]/)[0].slice(1))
                if (!relative || /[:\\\0]/.test(relative) || relative.split('/').some(x => !x || x === '..')) return ''
                if (Object.hasOwn(staged, relative)) return image(relative, staged[relative])
                const base = realpathSync('public')
                const filename = realpathSync(path.join(base, relative))
                const rel = path.relative(base, filename)
                if (rel.startsWith('..') || path.isAbsolute(rel) || !statSync(filename).isFile()) return ''
                return image(relative, filename)
            } catch { return '' }
        }
        const rendered = await markdown.render(body, { fileURL:pathToFileURL(file), frontmatter:data })
        const content = parse(rendered.code)
        // Astro's image service markers refer to original filenames. Use the draft
        // version in memory rather than triggering a build or an on-disk transform.
        for (const el of content.querySelectorAll('img')) {
            const marker = el.getAttribute('__ASTRO_IMAGE_')
            if (!marker) continue
            try {
                const { src, alt } = JSON.parse(marker)
                el.setAttribute('src', src)
                if (typeof alt === 'string') el.setAttribute('alt', alt)
                el.removeAttribute('__ASTRO_IMAGE_')
            } catch { /* An incomplete image marker is harmless while typing. */ }
        }
        for (const link of content.querySelectorAll('link')) {
            const href = link.getAttribute('href')
            if (!/^\/_astro\/ec\.[\w-]+\.css$/.test(href)) continue
            for (const plugin of plugins) {
                const css = await plugin.load?.('\0' + href)
                if (typeof css === 'string') styles.add(css)
            }
        }
        const html = await container.renderToString(joiner, {
            slots:{default:content.toString()}, props:{imageDir:data.imageDir || '', downloadDir:data.downloadDir}
        })
        const doc = parse(html)
        for (const node of doc.querySelectorAll('script,iframe,link,object,embed,meta,base')) node.remove()
        for (const img of doc.querySelectorAll('img')) {
            const url = picture(img.getAttribute('src') ?? '')
            img.removeAttribute('srcset')
            if (url) img.setAttribute('src', url)
            else img.removeAttribute('src')
        }
        const headings = rendered.metadata.headings.filter(h => h.depth >= 2)
        const level = Math.min(...headings.map(h => h.depth))
        const isDF = file.replaceAll('\\', '/').includes('/src/content/DF/')
        const page = await container.renderToString(article, {
            slots:{default:'<article>' + doc.toString() + '</article>'},
            props:{data, topHeadings:headings.filter(h => h.depth === level), shrinkOffset:isDF ? -19 : -5}
        })
        const background = 'src/assets/pictures/background/wp/' + (isDF ? 'df' : 'ctf') + '_hero_bg.png'
        let bg = ''
        try { bg = image(background, background) } catch { /* Missing optional hero image. */ }
        const result = `<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><style>${[...styles].join('\n')}
#hero{background-image:${bg ? 'url("' + bg + '")' : 'none'}}
html{scroll-behavior:auto!important}#mask{transition:none}
</style><body>${page}</body></html>`
        return { html:result, files }
    }
}

// Also embedded by html_preview.py. Astro and ordinary articles stay scriptless.
// Explicitly trusted HTML scripts run in an opaque iframe without same-origin.
function viewer() {
    const message = document.querySelector('output')
    const nonce = document.currentScript?.nonce
    function showError(error) {
        if (message.dataset.error === error && message.childElementCount) return
        message.dataset.error = error
        message.textContent = error
        const retry = document.createElement('button')
        retry.textContent = '重新渲染'
        retry.style.marginLeft = '12px'
        retry.onclick = async () => {
            retry.disabled = true
            try {
                await fetch('retry', {method:'POST'})
            } catch {
                message.textContent = '暂时无法连接本地预览，正在重试…'
            } finally { retry.disabled = false }
        }
        message.append(retry)
    }
    let frame, revision = 0, synced = -1, position = 0, skip = 0, timer, failures = 0, loading
    function bridge() {
        let skip = 0
        window.addEventListener('message', event => {
            if (event.source !== parent || !Number.isFinite(event.data?.position)) return
            const el = document.scrollingElement
            if (!el) return
            skip = performance.now() + 90
            el.scrollTop = event.data.position * (el.scrollHeight - el.clientHeight)
        })
        document.addEventListener('scroll', () => {
            const el = document.scrollingElement
            if (el && performance.now() >= skip)
                parent.postMessage({position:el.scrollTop / Math.max(1, el.scrollHeight - el.clientHeight)}, '*')
        })
    }
    function moved(value) {
        position = Math.min(1, Math.max(0, value))
        clearTimeout(timer)
        const current = revision
        timer = setTimeout(() => fetch('scroll/' + current + '/' + position,
            { method:'POST' }).catch(() => {}), 42)
    }
    window.addEventListener('message', event => {
        if (event.source === frame?.contentWindow && Number.isFinite(event.data?.position))
            moved(event.data.position)
    })
    function scroll() {
        if (!frame) return
        if (frame.scripts) {
            frame.contentWindow.postMessage({position}, '*')
            return
        }
        const doc = frame.contentDocument
        if (!doc?.scrollingElement) return
        skip = performance.now() + 90
        doc.querySelectorAll('#mask,#hero,.title-box,.hero-columns').forEach(n =>
            n.classList.toggle('shrink', position > 0.001))
        const element = doc.scrollingElement
        element.scrollTop = position * (element.scrollHeight - element.clientHeight)
    }
    function update(html, scripts, keep) {
        loading?.remove()
        const next = document.createElement('iframe')
        loading = next
        next.scripts = scripts === true
        next.sandbox = next.scripts ? 'allow-scripts' : 'allow-same-origin'
        next.style.visibility = 'hidden'
        next.onload = () => {
            if (!next.isConnected || loading !== next) return
            loading = null
            clearTimeout(timer)
            if (frame && keep === false) position = 0
            frame?.remove()
            frame = next
            frame.style.visibility = ''
            scroll()
            const doc = frame.contentDocument
            if (!doc) return
            doc.addEventListener('click', e => {
                const a = e.target.closest('a')
                if (!a) return
                e.preventDefault()
                const ref = a.getAttribute('href')
                if (ref?.startsWith('#')) doc.getElementById(ref.slice(1))?.scrollIntoView()
            })
            doc.addEventListener('scroll', () => {
                if (doc !== frame.contentDocument || performance.now() < skip) return
                const el = doc.scrollingElement
                if (!el) return
                const nextY = el.scrollTop / Math.max(1, el.scrollHeight - el.clientHeight)
                const flip = (position > 0.001) !== (nextY > 0.001)
                moved(nextY)
                if (flip) scroll()
            })
        }
        next.srcdoc = next.scripts
            ? html + '<script nonce="' + nonce + '">(' + bridge.toString() + ')()<\/script>'
            : html
        document.body.append(next)
    }
    async function poll() {
        try {
            const response = await fetch('status/' + revision, { cache:'no-store' })
            if (!response.ok) throw Error('status ' + response.status)
            const result = await response.json()
            if (result.close === true) {
                clearTimeout(timer)
                document.querySelectorAll('iframe').forEach(element => element.remove())
                message.textContent = '预览已关闭，可以关闭此窗口。'
                window.close()
                return
            }
            if (result.sync !== synced) {
                synced = result.sync
                position = result.position
                clearTimeout(timer)
                scroll()
            }
            if (result.html) {
                update(result.html, result.scripts, result.keep)
                revision = result.revision
            }
            failures = 0
            if (result.error) showError(result.error)
            else message.textContent = revision ? '' : '正在排版…'
            setTimeout(poll, 130)
        } catch {
            // A failed request or a frame still loading is not a shutdown signal.
            failures++
            if (failures >= 2) {
                message.textContent = failures < 8 ? '正在重新连接本地预览…' :
                    '暂时无法更新，正在重试。若编辑器已退出，可手动关闭此窗口。'
            }
            setTimeout(poll, Math.min(1000, 150 * failures))
        }
    }
    window.addEventListener('pagehide', e => {
        if (!e.persisted) navigator.sendBeacon('left')
    })
    poll()
}

let page = { revision:0, html:'', files:new Map(), error:'', sync:0, position:0 }
let pending, latest, running = false, render, closeTimer, closing = false
let lastPulse = 0, displayed = false
async function draw() {
    running = true
    try {
        render ??= await renderer()
        while (pending) {
            const current = pending
            pending = null
            try {
                const { html, files } = await render(current)
                if (!pending || pending.file === current.file) {
                    Object.assign(page, { html, files, error:'', keep:current.keep, revision:page.revision + 1 })
                }
            } catch (e) { page.error = '本次预览未更新。' + shortError(e) }
        }
    } catch (e) {
        // A plugin/config failure must leave the viewer available for a retry.
        page.error = '无法启动博客预览。' + shortError(e)
    } finally { running = false }
}

const server = createServer((request, response) => {
    const addr = '127.0.0.1:' + server.address().port
    const origin = 'http://' + addr
    const url = request.url
    function reply(code, text = '', type = 'text/plain') {
        response.writeHead(code, { 'Content-Type':type + '; charset=utf-8', 'Cache-Control':'no-store',
            'Referrer-Policy':'no-referrer', 'X-Content-Type-Options':'nosniff',
            'Cross-Origin-Resource-Policy':'same-origin' })
        response.end(text)
    }
    if (request.headers.host !== addr || !url.startsWith(route)
        || (request.headers.origin && request.headers.origin !== origin)) return reply(404)
    const action = url.slice(route.length)
    if (request.method === 'POST' && request.headers.origin === origin) {
        const match = action.match(/^scroll\/(\d+)\/(\d+(?:\.\d+)?)$/)
        if (match && +match[1] === page.revision && +match[2] <= 1) {
            page.position = +match[2]
            send({ position:page.position })
        } else if (action === 'left') {
            send({ viewer:'leaving' })
            clearTimeout(closeTimer)
            closeTimer = setTimeout(() => send({ pageLeft:true }), 5000)
            lastPulse = 0
        } else if (action === 'retry' && latest && page.error && !running) {
            page.error = ''
            pending = latest
            void draw()
        }
        return reply(204)
    }
    if (request.method !== 'GET') return reply(404)
    if (!action) {
        clearTimeout(closeTimer)
        send({ viewer:'opened' })
        displayed = false
        const nonce = token()
        response.setHeader('Content-Security-Policy', `default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; script-src 'nonce-${nonce}'; connect-src 'self'; frame-src 'self'; img-src 'self' data:; style-src 'unsafe-inline'; font-src 'self' data:`)
        return reply(200, `<!doctype html><html lang="zh"><meta charset="utf-8"><title>${appName} · 博客实时预览</title>
<style>body{margin:0;background:#1f1e33;color:#e8e2ff;font:16px "Microsoft YaHei UI",sans-serif}
iframe{position:absolute;inset:0;border:0;width:100%;height:100%}output{position:fixed;z-index:2;left:16px;top:16px;right:16px;background:#24233eed;padding:14px;border-radius:8px}output:empty{display:none}</style>
<body><output></output><script nonce="${nonce}">(${viewer.toString()})()</script></body></html>`, 'text/html')
    }
    if (/^status\/\d+$/.test(action)) {
        clearTimeout(closeTimer)
        // A dedicated browser may replace its initial process. Track real
        // requests, keeping the control pipe quiet between heartbeats.
        const now = Date.now()
        if (!displayed && action !== 'status/0') {
            displayed = true
            lastPulse = now
            send({ viewer:'displayed' })
        } else if (now - lastPulse >= 1000) {
            lastPulse = now
            send({ viewer:'alive' })
        }
        return reply(200, JSON.stringify({ revision:page.revision, sync:page.sync, position:page.position,
            html:action === 'status/' + page.revision ? undefined : page.html,
            keep:page.keep, error:page.error, close:closing }), 'application/json')
    }
    const resource = page.files.get(url)
    if (!resource) return reply(404)
    const stream = createReadStream(resource.filename)
    stream.on('error', () => response.headersSent ? response.destroy() : reply(404))
    stream.on('open', () => {
        response.writeHead(200, { 'Content-Type':resource.type, 'Cache-Control':'private, max-age=60',
            'Content-Security-Policy':"sandbox; default-src 'none'; style-src 'unsafe-inline'",
            'X-Content-Type-Options':'nosniff', 'Cross-Origin-Resource-Policy':'same-origin' })
        stream.pipe(response)
    })
})

const input = createInterface({ input:process.stdin })
input.on('line', line => {
    const packet = JSON.parse(line)
    if (packet.close === true) closing = true
    if (typeof packet.position === 'number') {
        page.position = packet.position
        page.sync++
    }
    if (packet.file) {
        latest = pending = packet
        if (!running) void draw()
    }
})
input.on('close', () => {
    // A broken parent pipe must not make a working browser window disappear.
    // Only an explicit close command from Editor may dismiss the window.
    setTimeout(() => process.exit(0), 1600)
})
server.on('error', e => { send({error:shortError(e)}); process.exitCode = 1 })
server.listen(0, '127.0.0.1', () => send({url:'http://127.0.0.1:' + server.address().port + route}))
