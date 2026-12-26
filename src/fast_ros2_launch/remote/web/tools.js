const $ = id => document.getElementById(id)
function load(url) {
    return new Promise((resolve,reject) => {
        const script = document.createElement('script')
        script.src = url
        script.onload = resolve
        script.onerror = () => reject(Error('终端资源加载失败'))
        document.head.append(script)
    })
}

function terminal(socket) {
    let channel, term, fit, libs, host
    const state = text => $('termState').textContent = text
    const send = msg => {
        if (channel?.readyState === 1) channel.send(new TextEncoder().encode(JSON.stringify(msg)+'\n'))
    }
    function resize() {
        if (!fit || $('term').hidden || !$('tools').open) return
        fit.fit()
        send({cols:term.cols,rows:term.rows})
    }
    new ResizeObserver(resize).observe($('console'))
    function end() {
        if (channel) channel.close()
        channel = null
        host = null
        state('终端已结束')
    }
    async function open(target) {
        if (channel && host === target) {
            resize()
            term?.focus()
            return
        }
        end()
        host = target
        state('正在打开交互式 SSH 终端…')
        if (!libs) {
            const css = document.createElement('link')
            css.rel = 'stylesheet'
            css.href = '/xterm/css/xterm.css'
            document.head.append(css)
            libs = Promise.all([load('/xterm/lib/xterm.js'),load('/addon-fit/lib/addon-fit.js')])
        }
        await libs
        if (host !== target || channel) return
        term?.dispose()
        term = new window.Terminal({cursorBlink:true,scrollback:3000,fontSize:15,
            fontFamily:'Consolas, monospace',theme:{background:'#102030',foreground:'#e3eff6'}})
        fit = new window.FitAddon.FitAddon()
        term.loadAddon(fit)
        term.open($('console'))
        fit.fit()
        const ws = channel = socket({mode:'terminal',target})
        ws.binaryType = 'arraybuffer'
        let failure, ready=false
        ws.onmessage = e => {
            if (channel !== ws) return
            if (!ready) {
                if (e.data !== 'ready') { failure = e.data; return }
                ready = true
                state('已连接 '+host+'  ·  收起面板保留终端，结束请用 exit')
                resize()
                term.focus()
                return
            }
            term.write(new Uint8Array(e.data))
        }
        term.onData(text => {
            if (!ready || channel !== ws) return
            const bytes = new TextEncoder().encode(text)
            for (let i=0; i<bytes.length; i+=8192) {
                send({input:btoa(String.fromCharCode(...bytes.subarray(i,i+8192)))})
            }
        })
        ws.onclose = () => {
            if (channel !== ws) return
            channel = null
            state(failure || '终端已退出。可新建终端。')
        }
    }
    $('restart').onclick = () => {
        if (channel && !confirm('结束当前终端并新建？')) return
        end()
        open($('toolHost').textContent).catch(e => state(e.message))
    }
    $('killTerm').onclick = end
    return {open,end,active:()=>!!channel}
}

function files(request,useDir) {
    let session=0
    function invalidate() { session++; serial++ }
    async function api(op,args) {
        const current=session
        const data=await request(op,args)
        if(current!==session) throw Error('文件面板已切换，请重新确认当前主机')
        return data
    }
    let folder='~', parent='/', offset=0, serial=0, doc=null
    function status(text) { $('fsStatus').textContent = text }
    function action(id,fn) {
        $(id).onclick = async () => {
            try { await fn() } catch(e) { status(e.message) }
        }
    }
    function button(title,fn) {
        const btn=document.createElement('button')
        btn.textContent = btn.title = title
        btn.onclick=async () => {
            try { await fn() } catch(e) { status(e.message) }
        }
        return btn
    }
    async function list(path, start=0, reset=false) {
        if(reset) $('filter').value=''
        const id=++serial
        status('正在读取目录…')
        $('listing').inert=true
        $('useDir').disabled=$('mkdir').disabled=$('upload').disabled=true
        let data
        try {data=await api('list',{path,offset:start,hidden:$('showHidden').checked,query:$('filter').value})}
        catch(e) {
            if(id===serial) {
                $('listing').replaceChildren()
                status(e.message)
            }
            return
        }
        if(id!==serial) return
        $('listing').inert=false
        $('useDir').disabled=$('mkdir').disabled=$('upload').disabled=false
        offset=start
        folder=$('directory').value=data.path
        parent=data.parent
        $('listing').replaceChildren()
        $('listing').scrollTop=0
        for(const row of data.rows) {
            const item=document.createElement('div')
            const path=(folder==='/'?'':folder)+'/'+row.name
            const dir=row.kind==='dir',link=row.kind==='link'
            const entry=button((dir?'▸  ':link?'↗  ':'')+row.name,()=>dir||link ? list(path,0,true):edit(path))
            const size=document.createElement('span'),time=document.createElement('span')
            size.textContent=dir?'目录':link?'链接':row.size<1024?row.size+' B':(row.size/1024).toFixed(1)+' KiB'
            time.textContent=new Date(row.mtime*1000).toLocaleString()
            item.append(entry,size,time)
            if(!dir && !link) item.append(button('下载',()=>download(path,row.name)))
            $('listing').append(item)
        }
        $('prev').disabled=!offset
        $('next').disabled=offset+150>=data.total
        $('page').textContent=data.total ? (offset+1)+' – '+(offset+data.rows.length)+' / '+data.total : '无匹配项'
        status('单击目录浏览，单击文本编辑。上传和下载上限 8 MiB，文本编辑上限 1 MiB。')
    }
    async function edit(path) {
        const id=++serial
        status('打开文件…')
        const data=await api('read',{path})
        if(id!==serial || !$('tools').open || $('fs').hidden) return
        doc=data
        $('editName').textContent=data.path
        $('editText').value=data.text
        $('editText').readOnly=$('write').disabled=!data.writable
        $('editStatus').textContent=data.writable?'UTF-8 · 保存时检查外部修改':'只读'
        status('已读取 '+path)
        $('editor').showModal()
    }
    function dirty(){return $('editor').open && $('editText').value!==doc?.text}
    window.addEventListener('beforeunload', e => {if(dirty()){e.preventDefault(); e.returnValue=true}})
    $('editor').oncancel=e=>{e.preventDefault();$('back').click()}
    $('back').onclick=()=>{
        if (dirty() && !confirm('放弃未保存的修改？')) return
        $('editor').close()
        $('editText').value=''
        doc=null
    }
    $('write').onclick=async()=>{
        const text=$('editText').value
        $('write').disabled=$('back').disabled=true
        try {
            const data=await api('write',{path:doc.path,tag:doc.tag,text})
            doc.tag=data.tag
            doc.text=text
            $('editStatus').textContent='保存成功'
            list(folder,offset).catch(e=>status(e.message))
        } catch(e) { $('editStatus').textContent=e.message }
        finally { $('write').disabled=$('back').disabled=false }
    }
    async function download(path,name) {
        status('下载中…')
        const data=await api('download',{path})
        const url=URL.createObjectURL(new Blob([Uint8Array.from(atob(data.data),c=>c.charCodeAt(0))]))
        const a=document.createElement('a')
        a.href=url
        a.download=name
        a.click()
        setTimeout(()=>URL.revokeObjectURL(url),30000)
        status('已发送到浏览器下载 · '+name)
    }
    $('directory').oninput=()=>{
        $('useDir').disabled=$('mkdir').disabled=$('upload').disabled=true
    }
    action('mkdir',async()=>{
        const name=prompt('在当前目录创建文件夹')
        if (!name) return
        await api('mkdir',{path:folder,name})
        await list(folder)
    })
    action('upload',()=>$('picker').click())
    $('picker').onchange=async()=>{
        const file=$('picker').files[0]
        if(!file) return
        $('picker').value=''
        if(file.size>8388608) return status('文件超过 8 MiB')
        const path=folder,id=serial
        const reader=new FileReader()
        reader.onload=async()=>{
            if(id!==serial || !$('tools').open || $('fs').hidden) return
            try {
                status('上传中…')
                await api('upload',{path,name:file.name,data:reader.result.split(',')[1]})
                await list(path)
                status('已上传 '+file.name)
            } catch(e) { status(e.message) }
        }
        reader.readAsDataURL(file)
    }
    action('useDir',()=>useDir(folder))
    action('browse',()=>list($('directory').value.trim()||'~'))
    action('homeDir',()=>list('~',0,true))
    action('parentDir',()=>list(parent,0,true))
    action('prev',()=>list(folder,Math.max(0,offset-150)))
    action('next',()=>list(folder,offset+150))
    $('showHidden').onchange=()=>$('browse').click()
    for(const id of ['directory','filter']) $(id).onkeydown=e=>{if(e.key==='Enter')$('browse').click()}
    $('tools').addEventListener('close',invalidate)
    function browse(reset) {
        if(reset) {
            folder='~'
            offset=0
            $('showHidden').checked=false
            $('listing').replaceChildren()
        }
        list(folder,offset,reset).catch(e=>status(e.message))
    }
    return {browse,invalidate}
}

export function tools({request,socket,target,useDir,installed}) {
    let host='',requestId=0
    const term=terminal(socket)
    const api=(op,args={})=>request({op,target:host,...args})
    const browser=files(api,useDir)
    async function service(op) {
        const ver=++requestId
        const report=$('svcReport')
        const actions=$('service').querySelectorAll('button')
        actions.forEach(b=>b.disabled=true)
        report.textContent='正在检查 '+host+' …'
        try {
            const data=await api(op)
            if(ver!==requestId) return
            report.textContent=[
                host+'   ·   Python '+data.python,
                '脚本   '+(data.verified?'已安装，校验通过':data.installed?'校验失败，请重新安装':'未安装'),
                '自动启动   '+(data.enabled?'已启用':'未启用'),
                '连接入口   '+(data.active?'就绪':'未运行'),
                data.directory,data.socket
            ].join('\n')
            if(['install','enable'].includes(op) && data.active) installed(host)
            $('install').textContent=data.installed?'更新并启用':'安装并启用'
            $('enable').disabled=!data.verified || data.active
            $('disable').disabled=!data.active && !data.enabled
            $('remove').disabled=!data.installed
        } catch(e) { if(ver===requestId) report.textContent=e.message }
        finally { if(ver===requestId) $('install').disabled=$('check').disabled=false }
    }
    for(const [id,title] of Object.entries({install:'安装或更新用户级脚本，并启用自动启动',enable:'启用自动启动',disable:'停用自动启动',remove:'卸载本应用的脚本和用户级单元'}))
        $(id).onclick=()=>{if(confirm(host+' · '+title+'？')) service(id)}
    $('check').onclick=()=>service('status')
    $('hideTools').onclick=()=>$('tools').close()
    for(const btn of document.querySelectorAll('[data-panel]')) btn.onclick=async()=>{
        const addr=target()
        if(!addr) { $('target').reportValidity(); return }
        const reset=host!==addr
        if(reset) {
            if(term.active()&&!confirm('切换主机将关闭原终端，继续？')) return
            term.end()
            requestId++
            $('directory').value=''
        }
        $('toolHost').textContent=host=addr
        browser.invalidate()
        const tab=btn.dataset.panel
        for(const section of $('tools').querySelectorAll('section')) section.hidden=section.id!==tab
        for(const b of $('tools').querySelectorAll('[data-panel]')) b.classList.toggle('active',b.dataset.panel===tab)
        if(!$('tools').open) $('tools').showModal()
        if(tab==='fs') browser.browse(reset || !$('directory').value)
        if(tab==='term') term.open(host).catch(e=>$('termState').textContent=e.message)
        if(tab==='service') service('status')
    }
    return () => term.end()
}
