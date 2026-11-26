'use strict';
const $ = id => document.getElementById(id);
const el = (tag, label, cls) => {
  const node = document.createElement(tag);
  if (label !== undefined) node.textContent = label;
  if (cls) node.className = cls;
  return node;
};
let projects=[], sessions=[], project='', session='', busy=false, sending=false, last='', generation=0;
let pending = null;
const uuid = () => crypto.randomUUID().replaceAll('-','');
const report = e => {$('notice').textContent=e.message;};
async function api(path, options={}) {
  const r=await fetch('./api/'+path, options);
  const data=await r.json().catch(() => ({}));
  if(!r.ok) throw new Error(data.error || (r.status===401?'请重新登录':'连接失败，请稍后重试'));
  return data;
}
function post(path, data) {
  return api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
}
function controls() {
  $('composer').querySelector('button').disabled = busy || sending || !project;
}
function title() {
  $('title').textContent=sessions.find(x=>x.id===session)?.title || '新会话';
  $('projectTitle').textContent=projects.find(x=>x.id===project)?.name || '';
}
async function showProjects(preferred) {
  projects=await api('projects');
  $('project').replaceChildren(...projects.map(p=>Object.assign(el('option',p.name),{value:p.id})));
  await pickProject(projects.some(p=>p.id===preferred)?preferred:projects[0].id);
}
async function loadSessions(pid=project) {
  const list=await api('projects/'+pid+'/sessions');
  if(pid!==project) return;
  sessions=list;
  $('sessions').replaceChildren(...sessions.map(s=>{
    const b=el('button',s.title); b.type='button';
    b.setAttribute('aria-current',String(session===s.id));
    b.onclick=()=>pickSession(s.id).catch(report);
    return b;
  }));
  title();
}
async function pickProject(id) {
  generation++;
  project=id; session=''; busy=false; last='';
  $('project').value=id;
  localStorage.setItem('palm-dsh-project',id);
  await loadSessions(id);
  if(project===id) await pickSession(localStorage.getItem('palm-dsh-session-'+id));
}
async function pickSession(sid) {
  generation++;
  session=sessions.some(s=>s.id===sid)?sid:sessions[0]?.id||'';
  localStorage.setItem('palm-dsh-session-'+project,session);
  for(const [i,b] of [...$('sessions').children].entries()) b.setAttribute('aria-current',String(sessions[i].id===session));
  title(); last=''; busy=false; controls();
  $('log').replaceChildren(el('div','在下方输入任务，或从项目文件上传附件。','empty'));
  await refresh();
}
async function refresh() {
  const version=generation, sid=session;
  if(!sid){$('connection').textContent='可以发送任务';return;}
  const tasks=await api('sessions/'+sid+'/tasks');
  if(version!==generation) return;
  const fingerprint=JSON.stringify(tasks);
  const wasBusy=busy;
  busy=tasks.some(t=>t.state==='running');
  controls();
  $('connection').textContent=busy?'任务在服务器上运行':'会话已同步';
  if(fingerprint===last)return;
  last=fingerprint;
  const nearEnd=window.scrollY+window.innerHeight>=document.documentElement.scrollHeight-180;
  $('log').replaceChildren(...(tasks.length ? tasks.map(t=>{
    const a=el('article');
    a.append(el('p',t.prompt,'message request'));
    if(t.reply) a.append(el('div',t.reply,'message reply'));
    a.append(el('p',t.stage,'stage'));
    return a;
  }) : [el('div','在下方输入任务，或从项目文件上传附件。','empty')]));
  if(nearEnd && tasks.length) window.scrollTo(0,document.documentElement.scrollHeight);
  if(wasBusy&&!busy){await loadSessions();if($('files').open) await listFiles();}
}
async function createSession(){
  const pid=project;
  const s=await post('projects/'+pid+'/sessions',{});
  if(project!==pid) return;
  await loadSessions(pid); await pickSession(s.id);
}
async function listFiles(){
  const pid=project;
  const files=await api('projects/'+pid+'/files');
  if(pid!==project) return;
  for(const folder of ['inbox','outbox']){
    const list=files.filter(f=>f.folder===folder);
    $(folder).replaceChildren(...(list.length?list.map(f=>{
      const item=el('li'), link=el('a',f.name);
      link.href='./api/projects/'+pid+'/download?'+new URLSearchParams({folder,name:f.name});
      item.append(link); return item;
    }):[el('li','暂无文件')]));
  }
}
$('project').onchange=e=>pickProject(e.target.value).catch(report);
$('addSession').onclick=()=>createSession().catch(report);
$('addProject').onclick=()=>$('newProject').showModal();
$('cancelProject').onclick=()=>$('newProject').close();
$('projectForm').onsubmit=async e=>{
  e.preventDefault();
  try{const p=await post('projects',{name:$('name').value});$('newProject').close();e.target.reset();await showProjects(p.id);}catch(err){report(err);}
};
$('openFiles').onclick=()=>{$('fileNotice').textContent='';$('files').showModal();listFiles().catch(e=>{$('fileNotice').textContent=e.message;});};
$('closeFiles').onclick=()=>$('files').close();
$('upload').onchange=async e=>{
  const file=e.target.files[0]; if(!file)return;
  $('fileNotice').textContent='正在上传…';
  try{
    await api('projects/'+project+'/upload',{method:'POST',headers:{'X-File-Name':encodeURIComponent(file.name)},body:file});
    $('fileNotice').textContent='已上传 '+file.name; await listFiles();
  }catch(err){$('fileNotice').textContent=err.message;}
  e.target.value='';
};
$('composer').onsubmit=async e=>{
  e.preventDefault();
  const prompt=$('prompt').value.trim();
  if(!prompt||busy||sending)return;
  sending=true;controls();$('notice').textContent='';
  try{
    if(!session) await createSession();
    if(!pending || pending.prompt!==prompt || pending.session!==session) pending={id:uuid(),prompt,session};
    await post('sessions/'+session+'/tasks',pending);
    pending=null;$('prompt').value='';await refresh();await loadSessions();
  }catch(err){report(err);}
  finally{sending=false;controls();}
};
showProjects(localStorage.getItem('palm-dsh-project')).catch(report);
setInterval(()=>refresh().catch(()=>{$('connection').textContent='连接中断，正在重连';}),1800);
