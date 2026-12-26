const $ = id => document.getElementById(id)
function options(box, labels) {
    const old = box.value
    if (JSON.stringify(labels) === JSON.stringify(Array.from(box.options, o => o.value))) return
    box.replaceChildren(...labels.map(label => new Option(label, label)))
    if (labels.includes(old)) box.value = old
}
function renderGraph(snapshot) {
    if (!snapshot) {
        $('flow').replaceChildren()
        $('topics').replaceChildren()
        $('rate').textContent = $('preview').textContent = ''
        $('laser').hidden = true
        return
    }
    const isTopic = $('kind').value === 'graph'
    const entries = snapshot[$('kind').value]
    options($('topics'), [isTopic ? '选择话题采样' : '选择服务', ...Object.keys(entries)])
    const name = $('topics').value, item = entries[name]
    $('flow').replaceChildren()
    $('rate').textContent = '域 ' + snapshot.domain + ' · ' + Object.keys(entries).length + ' 项'
    $('preview').textContent = ''
    $('laser').hidden = true
    if (!item) return
    for (const key of (isTopic ? ['pub', '', 'sub'] : ['client', '', 'server'])) {
        const block = document.createElement(key ? 'div' : 'strong')
        block.textContent = key ? (item[key].join('\n') || '暂无端点') : ' → '
        if (key) {
            const title = document.createElement('strong')
            title.textContent = {pub:'发布',sub:'订阅',client:'客户端',server:'服务端'}[key] + '\n'
            block.prepend(title)
        }
        $('flow').append(block)
    }
    $('rate').textContent += ' · ' + item.types.join(', ')
    if (!isTopic || name !== snapshot.target) return
    const sample = snapshot.sample
    $('rate').textContent += ' · ' + sample.hz.toFixed(1) + ' Hz · ' + sample.kb.toFixed(1) + ' KiB/s'
    $('preview').textContent = sample.error || sample.preview
    if (!sample.scan) return
    const canvas = $('laser'), ctx = canvas.getContext('2d')
    canvas.hidden = false
    ctx.clearRect(0,0,480,300)
    ctx.strokeStyle = '#426579'
    for (let r=30;r<=150;r+=30) {
        ctx.beginPath()
        ctx.arc(240,150,r,0,Math.PI*2)
        ctx.stroke()
    }
    ctx.fillStyle = '#76e6ca'
    const [angle, increment, ranges] = sample.scan
    ranges.forEach((v,i) => {
        if (!v) return
        const a = angle + increment*i
        ctx.fillRect(239 - 30*v*Math.sin(a),149 - 30*v*Math.cos(a),3,3)
    })
    ctx.fillStyle = 'white'
    ctx.fillText('↑ X     1 m / ring',12,18)
    ctx.fillRect(237,147,6,6)
}

function controls(proto) {
    const vars = new Map(), steps = new Map()
    $('steps').replaceChildren()
    $('vars').replaceChildren()
    if (!proto) return () => ({})
    for (const s of proto.steps) {
        const label = document.createElement('label'), field = document.createElement('input')
        field.type = 'checkbox'
        field.checked = s.enabled !== false
        field.onchange = () => {
            if (field.checked && s['x-agent-mode']) {
                for (const other of proto.steps)
                    if (other !== s && other['x-agent-mode']) steps.get(other.id).checked = false
            }
        }
        label.append(field, s.name || s.id)
        label.title = JSON.stringify(s,null,2)
        $('steps').append(label)
        steps.set(s.id, field)
    }
    for (const v of proto.variables) {
        const choices = v.type === 'bool' ? ['true','false'] : v.choices
        const label = document.createElement('label'), field = document.createElement(choices ? 'select' : 'input')
        if (choices) options(field, choices.map(String))
        field.value = v.default ?? ''
        field.placeholder = v.auto ? '自动' : v.type
        label.append(v.label || v.name, field)
        label.title = v.description || v.name
        $('vars').append(label)
        vars.set(v.name,field)
    }
    options($('preset'), ['选择预设', ...proto.presets.map(p => p.name)])
    $('preset').selectedIndex = 0
    $('preset').onchange = () => {
        const p = proto.presets[$('preset').selectedIndex - 1]
        if (!p) return
        for (const [k,v] of Object.entries(p.steps || {})) steps.get(k).checked = v
        for (const [k,v] of Object.entries(p.values || {})) vars.get(k).value = v ?? ''
    }
    return () => {
        const values = Object.create(null)
        for (const v of proto.variables) {
            const input = vars.get(v.name).value
            if (!input && v.auto) continue
            if (!input && ['int','float'].includes(v.type)) throw Error(v.name + ' 需要数字')
            values[v.name] = v.type === 'bool' ? input === 'true' :
                ['int','float'].includes(v.type) ? Number(input) : input
        }
        return {values,steps:[...steps].filter(([,box])=>box.checked).map(([k])=>k)}
    }
}

export function workspace(ws, closed, config, changed) {
    const section = $('lite'), clean = section.cloneNode(true)
    section.hidden = false
    let manual = false
    let restoreWatch = !!config.watch
    $('domain').value = config.domain || ''
    let saving = null, scannedPath = ''
    let pending = '', busy = false, dirty = false, filename, read, folder, files, hasProtocol
    const decoder = new TextDecoder()
    ws.binaryType = 'arraybuffer'
    function send(op, args={}) {
        if (ws.readyState !== 1) return
        ws.send(new TextEncoder().encode(JSON.stringify({...args,op})+'\n'))
    }
    function receive(data) {
        if (data.error) {
            $('notice').textContent = data.error
            saving = null
        }
        if (data.root) {
            $('columns').inert = false
            $('path').value = scannedPath = data.root
            changed(data.root)
            if (restoreWatch) {
                send('watch',{topic:'',domain:$('domain').value.trim()})
            }
            $('notice').textContent = data.warnings.filter(w => !w.startsWith('未发现 fast_ros2_launch.json')).join(' · ')
            $('build').textContent = '构建'
            $('summary').textContent = data.packages.length + ' 个包 · ' + (data.protocol?.name || '无协议')
            hasProtocol = !!data.protocol
            options($('targets'), [...(hasProtocol ? ['启动协议'] : []), ...data.targets])
            $('targets').selectedIndex = 0
            $('targets').onchange()
            read = controls(data.protocol)
            $('filename').textContent = '选择已有 UTF-8 源文件'
            $('source').value = ''
            $('source').disabled = $('save').disabled = true
            filename = null
            dirty = false
        }
        if (data.files) {
            folder = data.folder
            files = data.files
            options($('files'),files.map(([path,dir]) => path + (dir ? '/' : '')))
            $('files').selectedIndex = 0
        }
        if (data.file) {
            filename = data.file
            $('filename').textContent = filename
            $('build').textContent = '构建'
            $('source').value = data.text
            $('source').disabled = $('save').disabled = false
            dirty = false
        }
        if (data.saved) {
            $('notice').textContent = data.saved === true ? '已写入 ' + filename : data.saved
            if (saving === $('source').value) dirty = false
            saving = null
            $('build').textContent = dirty ? '保存并构建' : '构建'
        }
        if ('busy' in data) {
            busy = data.busy
            const h=data.health
            if (h?.MemTotal) {
                $('metrics').hidden=false
                $('metrics').textContent='负载 ' + h.load.toFixed(2) + '   ·   可用内存 ' + h.MemAvailable + ' MiB   ·   磁盘剩余 ' + (h.free/1024).toFixed(1) + ' GiB'
            }
            $('state').textContent = busy ? '运行中' : '空闲'
            $('stop').disabled = !busy
            $('launch').disabled = busy || !$('targets').value
            $('build').disabled = busy || !read
            options($('logs'),data.logs)
            for (const [key,text] of [['events',data.events.join('\n')],['tail',data.output]]) {
                const box = $(key)
                if (box.textContent !== text) {
                    box.textContent = text
                    box.scrollTop = box.scrollHeight
                }
            }
            renderGraph(data.monitor)
        }
    }
    ws.onmessage = event => {
        pending += decoder.decode(event.data,{stream:true})
        const lines = pending.split('\n')
        pending = lines.pop()
        for (const line of lines) {
            try {receive(JSON.parse(line))}
            catch(e) {
                $('notice').textContent='数据格式异常，已暂停连接。'+e.message
                manual=true
                ws.close()
                break
            }
        }
    }
    const timer = setInterval(() => send('poll',{log:$('logs').value}),1000)
    const discard = () => !dirty || confirm('放弃未保存的修改？')
    const warn = e => {
        if (busy || dirty) {e.preventDefault();e.returnValue = true}
    }
    window.addEventListener('beforeunload',warn)
    ws.onclose = () => {
        clearInterval(timer)
        if (!dirty) window.removeEventListener('beforeunload',warn)
        if (dirty) {
            $('notice').textContent = '连接中断，请先复制未保存的内容，再返回连接页。'
            $('metrics').textContent = '已断开'
            section.querySelectorAll('button').forEach(b => {b.disabled = b.id !== 'close'})
            $('close').onclick = () => {if (discard()) {window.removeEventListener('beforeunload',warn);section.replaceWith(clean);closed(true)}}
        } else {section.replaceWith(clean);closed(manual)}
    }
    $('close').onclick = () => {
        if (discard() && (!busy || confirm('断开将请求停止本次任务。仍要断开？'))) {
            dirty = false
            manual = true
            ws.close()
        }
    }
    $('path').oninput = () => {
        const changed = $('path').value.trim() !== scannedPath
        $('columns').inert = changed
        $('notice').textContent = changed ? '按 Enter 扫描新工作区' : ''
    }
    $('path').onkeydown = e => {if(e.key === 'Enter') $('scan').click()}
    $('scan').onclick = () => {if(discard()) send('scan',{path:$('path').value.trim()})}
    $('targets').onchange = () => {
        $('protocol').hidden = !hasProtocol || $('targets').selectedIndex !== 0
        $('manual').hidden = !$('protocol').hidden
    }
    $('launch').onclick = () => {
        try {
            if ($('path').value.trim() !== scannedPath) throw Error('工作区路径已变更，请重新扫描')
            if (!$('protocol').hidden) send('launch', read())
            else send('run',{index:$('targets').selectedIndex - Number(hasProtocol),args:JSON.parse($('args').value)})
        } catch(e) { $('notice').textContent = e.message }
    }
    $('stop').onclick = () => send('stop')
    $('open').onclick = () => {
        const item = files?.[$('files').selectedIndex]
        if (item && (item[1] || discard())) send(item[1] ? 'files':'open',{path:item[0]})
    }
    $('up').onclick = () => send('files',{path:folder?.split('/').slice(0,-1).join('/') || '.'})
    $('source').oninput = () => {dirty = true}
    const save = build => {
        saving = $('source').value
        send('save',{build,path:filename,text:saving,package:$('package').value})
    }
    $('save').onclick = () => save(false)
    $('build').onclick = () => dirty ? save(true) : send('build',{package:$('package').value})
    $('source').addEventListener('input', () => {$('build').textContent = '保存并构建'})
    $('watch').onclick = () => {
        restoreWatch = true
        $('notice').textContent = ''
        send('watch',{topic:'',domain:$('domain').value.trim()})
    }
    $('unwatch').onclick = () => {
        restoreWatch = false
        send('unwatch')
        renderGraph(null)
    }
    $('kind').onchange = () => { $('topics').replaceChildren(); send('sample',{topic:''}) }
    $('topics').onchange = () => send('sample',{topic:$('kind').value === 'graph' && $('topics').selectedIndex>0 ? $('topics').value : ''})
    send('poll',{log:''})
    if(config.workspace) send('scan',{path:config.workspace})
}
