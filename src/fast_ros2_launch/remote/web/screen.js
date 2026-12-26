import RFB from './core/rfb.js'
import {workspace} from './workspace.js'
import {tools} from './tools.js'

const $ = s => document.querySelector(s)
const token = location.hash.slice(1) || sessionStorage.getItem('frl')
history.replaceState(null,'','/')
let rfb, remoteText='', active, manual, retryTimer, retries=0, profiles=[]
function info(message,error=false) {
    $('#info').textContent=message
    $('#info').classList.toggle('error',error)
}
async function request(data) {
    const response=await fetch(data?'/action':'/alive',{
        method:'POST',headers:{'X-FRL':token,'Content-Type':'application/json'},
        body:data?JSON.stringify(data):undefined
    })
    if(response.status===403) throw Error('本次链接已过期，请重新打开客户端')
    if(response.status===413) throw Error('请求超出大小限制')
    const result=await response.json()
    if(result.error) throw Error(result.error)
    return result
}
function socket(options) {
    const ws=new WebSocket('ws://'+location.host+'/session')
    ws.onopen=()=>ws.send(JSON.stringify({...options,token}))
    return ws
}
function read() {
    return {
        target:$('#target').value.trim(),root:$('#root').value.trim(),mode:$('#mode').value,
        workspace:$('#workdir').value.trim(),domain:$('#defaultDomain').value.trim(),
        watch:$('#monitor').checked,auto:$('#auto').checked,retry:$('#retry').checked
    }
}
const modes={lite:'轻量 SSH',managed:'托管 SSH',full:'完整桌面'}
function modeChange() {
    const mode=$('#mode').value, full=mode==='full'
    $('#root').hidden=$('label[for=root]').hidden=$('#root').disabled=!full
    $('#autoFields').hidden=full
    $('main p').textContent={
        full:'在远端 Linux 上运行完整界面。工作区、构建和仿真均留在主机上。',
        lite:'临时传送脚本，无需安装桌面或服务。断开后请求停止本次任务。',
        managed:'连接用户级服务，自动回传主机状态。首次使用请先打开「远端服务」安装。'
    }[mode]
    $('details p:last-child').textContent=full?'断开会保留桌面，退出请停止任务并关闭远端窗口。':
        '轻量与托管模式均需 Python 3.10+，断线后请检查设备。重连仅恢复查看，不会重放命令或启动工程。'
}
function fill(row) {
    $('#target').value=row.target
    $('#root').value=row.root
    $('#mode').value=row.mode||'full'
    $('#workdir').value=row.workspace||''
    $('#defaultDomain').value=row.domain||''
    $('#monitor').checked=!!row.watch
    $('#auto').checked=!!row.auto
    $('#retry').checked=!!row.retry
    $('#remember').checked=true
    modeChange()
}
async function update(op='profiles',row={}) {
    const data=await request({...row,op})
    profiles=data.profiles
    const history=$('#history')
    history.replaceChildren()
    if(!profiles.length) history.textContent='暂无连接记录'
    for (const profile of profiles) {
        const line=document.createElement('div')
        line.className='row'
        const pick=document.createElement('button'),badge=document.createElement('span'),forget=document.createElement('button')
        pick.textContent=pick.title=profile.target
        pick.onclick=()=>{cancel();fill(profile);info('已载入连接设置')}
        badge.textContent=(profile.auto?'自动 · ':'')+modes[profile.mode]
        forget.textContent='忘记'
        forget.onclick=async()=>{
            if(!confirm('忘记 '+profile.target+' 的本机连接设置？'))return
            cancel()
            try {
                await update('forget',profile)
                if($('#target').value.trim()===profile.target) {
                    $('#auto').checked=$('#remember').checked=false
                }
                info('已移除本机记忆')
            } catch(e) { info(e.message,true) }
        }
        line.append(pick,badge,forget)
        history.append(line)
    }
}
function cancel() {
    clearTimeout(retryTimer)
    retryTimer=null
    retries=0
}
function validate(row) {
    if(row.mode!=='full' && row.watch && !row.workspace) throw Error('请填写可信工作区后再启用 ROS 监控')
    if(row.domain && (!/^\d+$/.test(row.domain) || +row.domain>232)) throw Error('ROS 域应在 0 至 232 之间')
}
$('#saveProfile').onclick=async()=>{
    cancel()
    try {
        const row=read()
        validate(row)
        await update('remember',row)
        $('#remember').checked=true
        info('连接设置已保存')
    } catch(e) { info(e.message,true) }
}
$('#mode').onchange=modeChange
$('#auto').onchange=()=>{if($('#auto').checked) $('#remember').checked=true}
$('#remember').onchange=()=>{if(!$('#remember').checked) $('#auto').checked=false}
$('form').oninput=()=>{if(retryTimer) {cancel();info('已取消自动重试')}}
const endTerminal=tools({
    request,socket,target:()=>active?.target||$('#target').value.trim(),
    useDir:path=>{
        if(active?.mode==='full') {alert('完整桌面请在远端工具栏添加工作区');return}
        if(active) {
            $('#path').value=path
            $('#path').dispatchEvent(new Event('input'))
            $('#scan').click()
        } else {
            if($('#mode').value==='full') $('#mode').value='lite'
            modeChange()
            $('#workdir').value=path
        }
        $('#tools').close()
    },
    installed:host=>{
        if(!active && $('#target').value.trim()===host) {
            $('#mode').value='managed'
            modeChange()
            info('服务已就绪，连接后可自动记住托管模式')
        }
    }
})

function show(row) {
    $('main').hidden=!!row
    $('#toolbar').hidden=!row
    $('#view').hidden=$('nav').hidden=row?.mode!=='full'
    $('#host').textContent=row?.target||''
    $('#metrics').hidden=true
    $('#zoom').textContent='原始比例'
    $('#start').disabled=!!row
    $('#welcome').inert=false
}
function disconnected(row,planned,error='') {
    if(active!==row)return
    active=null
    show(null)
    if(planned) endTerminal()
    info(error||(row.mode==='full'?'连接结束。关闭远端窗口才会释放桌面。':'连接结束，请核对远端任务状态。'),!!error)
    if(planned||!row.retry||retries>=4||/permission denied|host key|主机验证|托管服务未启动/i.test(error))return
    const wait=2**(++retries)
    info('SSH 已断开，'+wait+' 秒后重试 ('+retries+'/4)。编辑表单可取消。')
    retryTimer=setTimeout(()=>connect(row),wait*1000)
}
function connect(row) {
    if(active)return
    try {validate(row)} catch(e){info(e.message,true);return}
    manual=false
    active=row
    const remember=$('#remember').checked
    $('#welcome').inert=true
    $('#start').disabled=true
    info('正在建立 '+modes[row.mode]+' 连接…')
    const ws=socket(row)
    let failure='', attached=false, stable, normal=false
    ws.addEventListener('close',e=>{normal=e.code===1000})
    function persist(){
        if(remember) update('remember',row).catch(e=>{
            $('#host').textContent=row.target+' · 记忆失败 '+e.message
        })
    }
    ws.onclose=()=>{if(!attached)disconnected(row,false,failure||'连接失败，请检查 SSH 与网络')}
    ws.onmessage=event=>{
        if(event.data!=='ready'){failure=event.data;return}
        attached=true
        show(row)
        stable=setTimeout(()=>{retries=0},15000)
        const finish=planned=>{clearTimeout(stable);disconnected(row,planned)}
        if(row.mode!=='full'){
            persist()
            workspace(ws,finish,row,path=>{
                if(row.workspace!==path) {
                    row.workspace=$('#workdir').value=path
                    persist()
                }
            })
            return
        }
        rfb=new RFB($('#view'),ws,{shared:true})
        rfb.scaleViewport=true
        rfb.qualityLevel=8
        rfb.addEventListener('connect',()=>{rfb.focus();persist()})
        rfb.addEventListener('clipboard',e=>{remoteText=e.detail.text})
        rfb.addEventListener('disconnect',()=>{
            $('#clipboard').close()
            $('#clipboard textarea').value=remoteText=''
            rfb=null
            finish(manual||normal)
        })
    }
}
$('form').onsubmit=e=>{e.preventDefault();cancel();connect(read())}
$('#leave').onclick=()=>{manual=true;rfb.disconnect()}
async function init() {
    const config=await request()
    sessionStorage.setItem('frl',token)
    fill(config)
    $('#start').disabled=false
    setInterval(()=>request().catch(()=>info('本机连接器已关闭，请重新启动。',true)),25000)
    await update()
    const startup=profiles.find(p=>p.auto)
    if(!config.explicit && profiles.length)fill(startup||profiles[0])
    info('借助本机 OpenSSH 认证，连接记忆不保存密码或密钥。')
    if(startup && !config.explicit)connect(read())
}
init().catch(e=>info(e.message,true))
$('#zoom').onclick = () => {
    rfb.scaleViewport = !rfb.scaleViewport
    $('#zoom').textContent = rfb.scaleViewport ? '原始比例' : '适应窗口'
    rfb.focus()
}
$('#swap').onclick = () => {
    rfb.sendKey(0xffe9, 'AltLeft', true)
    rfb.sendKey(0xff09, 'Tab')
    rfb.sendKey(0xffe9, 'AltLeft', false)
    rfb.focus()
}
$('#full').onclick = () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()
document.onfullscreenchange = () => {
    $('#full').textContent = document.fullscreenElement ? '退出全屏' : '全屏'
    rfb?.focus()
}
$('#clip').onclick = () => {
    $('#clipboard textarea').value = remoteText
    $('#clipboard').showModal()
    $('#clipboard textarea').select()
}
$('#clipboard').onclose = () => rfb?.focus()
$('#cancel').onclick = () => $('#clipboard').close()
$('#copy').onclick = async () => {
    try {
        await navigator.clipboard.writeText($('#clipboard textarea').value)
        $('#clipboard').close()
    } catch { $('#clipboard textarea').select() }
}
$('#send').onclick = () => {
    rfb.clipboardPasteFrom($('#clipboard textarea').value)
    $('#clipboard').close()
}
