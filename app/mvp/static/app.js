'use strict';
const $ = id => document.getElementById(id);
const state = {user:null,projects:[],members:[],project:null,tasks:[],task:null,index:0,dirty:false,selected:null,tool:'draw',image:null,scale:1,gesture:null,busy:false,pendingSave:null,actionBusy:false,schemas:[],schemaDraft:[],autoNames:new Set(),drawLabel:null};
const statusNames = {in_progress:'В работе',submitted:'На проверке',returned:'На доработке',accepted:'Принято'};
const roleNames = {admin:'Администратор',manager:'Менеджер',annotator:'Разметчик',reviewer:'Проверяющий'};
const uuid = () => crypto.randomUUID();
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(path,options={}){const headers={...options.headers}; if(options.body && !(options.body instanceof FormData))headers['Content-Type']='application/json';const response=await fetch(path,{credentials:'same-origin',...options,headers});if(!response.ok){let detail;try{detail=await response.json();}catch{}const raw=detail?.error?.message||detail?.detail?.messages?.join?.(' ')||detail?.detail||detail?.message;const message=typeof raw==='string'?raw:response.status===401?'Сессия завершилась. Войдите снова.':response.status===403?'Недостаточно прав для этого действия.':response.status===409?'Данные изменились в другом окне.':'Не удалось выполнить действие. Повторите попытку.';const error=new Error(message);error.status=response.status;throw error;}return response.status===204?null:response.json();}
function notice(message){$('notice').textContent=message;$('notice').hidden=!message;}
function item(){return state.task?.items[state.index];}
function dirty(value=true){state.dirty=value;$('save-status').textContent=value?'Есть несохранённые изменения':state.task?'Все изменения сохранены':'';$('save-status').classList.toggle('dirty',value);$('save').disabled=!value||!state.task?.can_edit||state.busy;}
function setBusy(value){state.busy=value;$('save').disabled=value||!state.dirty||!state.task?.can_edit;for(const id of ['refresh','project','back','tasks-nav','logout'])$(id).disabled=value;$('prev').disabled=value||state.index===0;$('next').disabled=value||state.index>=(state.task?.items.length||0)-1;}
async function preserve(){if(!state.dirty)return true; if(confirm('Сохранить изменения перед переходом? Нажмите «Отмена», чтобы остаться на снимке.'))return await save();return false;}
function userLabel(user){return user.full_name||user.name||user.email||'Пользователь';}
async function boot(){try{state.user=await api('/auth/me');$('login').hidden=true;$('workspace').hidden=false;$('user-name').textContent=userLabel(state.user);$('avatar').textContent=userLabel(state.user).charAt(0).toUpperCase();state.projects=await api('/api/mvp/projects');$('project').innerHTML=state.projects.map(p=>`<option value="${escapeHTML(p.id)}">${escapeHTML(p.name)}</option>`).join('');if(state.projects.length){let preferred=new URLSearchParams(location.search).get('project');try{preferred=preferred||localStorage.getItem('annotation-studio-project');}catch{}await loadProject(state.projects.find(p=>String(p.id)===preferred)?.id||state.projects[0].id);}else{$('task-list').innerHTML='<div class="empty"><h2>Пока нет проектов</h2><p>Попросите администратора добавить вас в проект.</p></div>';$('refresh').disabled=true;}}catch(error){if(error.status===401){$('login').hidden=false;$('workspace').hidden=true;}else{$('login').hidden=false;$('login-error').textContent=error.message;}}}
async function loadProject(id){state.project=state.projects.find(p=>String(p.id)===String(id));try{localStorage.setItem('annotation-studio-project',String(id));}catch{}$('project').value=id;state.task=null;dirty(false);$('editor-view').hidden=true;$('task-list-view').hidden=false;$('page-title').textContent='Задачи';$('breadcrumb').textContent=(state.project?.name||'Проект')+' / ЗАДАЧИ';$('new-task').hidden=!['admin','manager'].includes(state.project?.role);$('manage-classes').hidden=$('new-task').hidden;notice('');$('task-list').innerHTML='<div class="empty">Загружаем задачи…</div>';try{const [tasks,members]=await Promise.all([api(`/api/mvp/projects/${id}/tasks`),api(`/api/mvp/projects/${id}/members`)]);if(String(state.project?.id)!==String(id))return;state.tasks=tasks;state.members=members;renderTasks();}catch(error){notice(error.message);$('task-list').innerHTML='<div class="empty">Не удалось загрузить задачи. Нажмите «Обновить».</div>';}}
function renderTasks(){ $('task-count').textContent=state.tasks.length+' задач';if(!state.tasks.length){$('task-list').innerHTML='<div class="empty"><h2>Здесь появятся ваши задачи</h2><p>'+(['admin','manager'].includes(state.project.role)?'Создайте первую задачу и загрузите снимки для разметки.':'Пока вам не назначили задачу. Загляните сюда позже.')+'</p></div>';return;} $('task-list').innerHTML=state.tasks.map(t=>`<button class="task-card" data-task="${escapeHTML(t.id)}"><span class="task-symbol">▧</span><span class="task-card-content"><h3>${escapeHTML(t.title)}</h3><span class="task-meta">${t.items?.length??t.item_count??t.items_count??'—'} снимков${t.assignee_id?' · '+escapeHTML(state.members.find(m=>m.id===t.assignee_id)?.full_name||'Назначен разметчик'):''}</span></span><span class="status ${escapeHTML(t.status)}">${escapeHTML(statusNames[t.status]||t.status)}</span><span aria-hidden="true">→</span></button>`).join('');}
async function openTask(id){if(!await preserve())return;notice('');try{state.task=await api(`/api/mvp/tasks/${id}`);state.index=0;state.selected=null;state.autoNames.clear();state.drawLabel=null;dirty(false);$('task-list-view').hidden=true;$('editor-view').hidden=false;$('page-title').textContent=state.task.title;$('breadcrumb').textContent=(state.project?.name||'Проект')+' / '+(statusNames[state.task.status]||state.task.status);$('new-task').hidden=true;$('manage-classes').hidden=true;$('task-actions').innerHTML=`<span class="status ${escapeHTML(state.task.status)}">${escapeHTML(statusNames[state.task.status]||state.task.status)}</span>`+(state.task.can_submit?'<button class="primary" id="submit-task">На проверку →</button>':'')+(state.task.can_export?`<a class="secondary" href="/api/mvp/tasks/${encodeURIComponent(state.task.id)}/export">↓ Скачать YOLO</a>`:'');$('review-panel').hidden=!state.task.can_review;$('review-feedback').hidden=!state.task.review_comment;$('review-feedback-text').textContent=state.task.review_comment||'';$('review-comment').value='';$('editor-help').textContent=state.task.can_edit?'Обведите каждый объект рамкой.':'Разметка доступна для просмотра.';for(const id of ['draw-tool','select-tool','delete-box','negative'])$(id).disabled=!state.task.can_edit;renderDrawClasses();await loadImage();}catch(error){notice(error.message);}}
async function loadImage(){const current=item();$('conflict').hidden=true;state.selected=null;state.image=null;if(!current){renderBoxes();return;}$('image-name').textContent=current.name;$('image-index').textContent=`${state.index+1} из ${state.task.items.length} · ${current.width} × ${current.height}`;$('prev').disabled=state.index===0;$('next').disabled=state.index===state.task.items.length-1;$('negative').checked=current.result==='negative';renderBoxes();$('image-loading').hidden=false;const image=new Image();const expected=current.id;image.onload=()=>{if(item()?.id!==expected)return;state.image=image;$('image-loading').hidden=true;resizeCanvas();};image.onerror=()=>{if(item()?.id!==expected)return;$('image-loading').hidden=true;notice('Не удалось загрузить снимок. Попробуйте обновить задачу.');};image.src=current.image_url;}
function resizeCanvas(){const img=state.image;if(!img)return;const wrap=$('canvas-wrap');state.scale=Math.min(wrap.clientWidth/img.naturalWidth,wrap.clientHeight/img.naturalHeight);const canvas=$('canvas');canvas.width=Math.max(1,Math.round(img.naturalWidth*state.scale));canvas.height=Math.max(1,Math.round(img.naturalHeight*state.scale));draw();}
function draw(){const canvas=$('canvas'),ctx=canvas.getContext('2d');ctx.clearRect(0,0,canvas.width,canvas.height);if(!state.image)return;ctx.drawImage(state.image,0,0,canvas.width,canvas.height);const boxes=[...(item()?.boxes||[])];if(state.gesture?.kind==='draw')boxes.push(state.gesture.preview);for(const box of boxes){if(!box)continue;const selected=box.id===state.selected;const x=box.xmin*state.scale,y=box.ymin*state.scale,w=(box.xmax-box.xmin)*state.scale,h=(box.ymax-box.ymin)*state.scale;ctx.strokeStyle=selected?'#ecf390':'#91e378';ctx.fillStyle=selected?'#ecf39020':'#91e37815';ctx.lineWidth=selected?2.5:2;ctx.fillRect(x,y,w,h);ctx.strokeRect(x,y,w,h);ctx.font='11px -apple-system, sans-serif';ctx.fillStyle=ctx.strokeStyle;const caption=box.name||automaticName(box,boxes.indexOf(box));ctx.fillRect(x,Math.max(0,y-21),Math.min(canvas.width,ctx.measureText(caption).width+14),21);ctx.fillStyle='#17331e';ctx.fillText(caption,x+7,Math.max(14,y-6));if(selected&&state.task.can_edit){for(const [cx,cy] of [[x,y],[x+w,y],[x,y+h],[x+w,y+h]]){ctx.fillStyle='#faffdb';ctx.fillRect(cx-4,cy-4,8,8);ctx.strokeRect(cx-4,cy-4,8,8);}}}}
function taskLabels() {
    return state.task?.label_schema?.labels || [{id: 'object', name: 'Объект'}];
}

function labelName(id) {
    return taskLabels().find(label => label.id === id)?.name || id || 'Объект';
}

function textError(value) {
    if (/[\u0000\r\n]/.test(value)) return 'Уберите нулевой символ и переносы строк.';
    const invalidUnicode = Array.from(value).some(char => {
        const code = char.charCodeAt(0);
        return char.length === 1 && code >= 0xD800 && code <= 0xDFFF;
    });
    return invalidUnicode ? 'Текст содержит недопустимый символ Unicode.' : '';
}

function templateError(value) {
    const invalidText = textError(value);
    if (invalidText) return invalidText;
    if (!value.trim() || Array.from(value).length > 255) return 'Укажите шаблон длиной от 1 до 255 символов.';
    if (!value.includes('{index}')) return 'Добавьте {index} — номер объекта обязателен.';
    const remainder = value.replace(/\{class\}|\{index\}/g, '');
    return /[{}]/.test(remainder) ? 'Используйте только {class} и {index} в фигурных скобках.' : '';
}

function automaticName(box, index) {
    const template = state.task?.object_name_template || '{class}-{index}';
    const name = template.replace(/\{class\}|\{index\}/g, key =>
        key === '{class}' ? labelName(box.label_id) : String(index + 1).padStart(3, '0')
    );
    return Array.from(name).slice(0, 255).join('');
}

function uniqueAutomaticName(box, index) {
    const names = new Set((item()?.boxes || [])
        .map((other, i) => other.id !== box.id ? (other.name || automaticName(other, i)) : null)
        .filter(name => name !== null));
    const base = automaticName(box, index);
    let candidate = base;
    let offset = 0;
    while (names.has(candidate)) {
        offset++;
        candidate = automaticName(box, index + offset);
        if (candidate === base || names.has(candidate)) {
            const suffix = '-' + String(index + offset + 1).padStart(3, '0');
            candidate = Array.from(base).slice(0, 255 - suffix.length).join('') + suffix;
        }
    }
    return candidate;
}

function renderDrawClasses() {
    const labels = taskLabels();
    if (!labels.some(label => label.id === state.drawLabel)) state.drawLabel = labels[0]?.id;
    $('draw-class').innerHTML = labels.map(label =>
        `<option value="${escapeHTML(label.id)}">${escapeHTML(label.name)}</option>`
    ).join('');
    $('draw-class').value = state.drawLabel;
    $('draw-class').disabled = !state.task.can_edit || state.busy || !!state.pendingSave;
    $('draw-class').parentElement.hidden = labels.length === 1;
}

function renderBoxes() {
    const boxes = item()?.boxes || [];
    const locked = !state.task?.can_edit || state.busy || !!state.pendingSave;
    const labels = taskLabels();
    $('box-list').innerHTML = boxes.length ? boxes.map((box, index) => {
        const id = escapeHTML(box.id);
        const disabled = locked ? 'disabled' : '';
        const options = labels.map(label => `<option value="${escapeHTML(label.id)}" ${box.label_id === label.id ? 'selected' : ''}>${escapeHTML(label.name)}</option>`).join('');
        const classControl = labels.length > 1
            ? `<label>Класс<select data-label="${id}" ${disabled}>${options}</select></label>`
            : `<span class="box-class">Класс: ${escapeHTML(labelName(box.label_id))}</span>`;
        const autoName = uniqueAutomaticName(box, index);
        return `<div class="box-row ${state.selected === box.id ? 'selected' : ''}" data-box="${id}">
            <div class="box-row-heading">
                <button type="button" class="box-select text-button" data-select="${id}" aria-label="Выбрать рамку ${index + 1}" aria-pressed="${state.selected === box.id}"><span class="box-dot"></span> Рамка ${index + 1}</button>
                ${state.task.can_edit ? `<button type="button" class="text-button" data-delete="${id}" aria-label="Удалить рамку ${index + 1}" ${disabled}>×</button>` : ''}
            </div>
            ${classControl}
            <label>Имя объекта<input data-name="${id}" value="${escapeHTML(box.name || automaticName(box, index))}" maxlength="255" ${disabled}></label>
            ${state.task.can_edit ? `<button type="button" class="text-button auto-name" data-auto="${id}" ${disabled} title="Заменить текущее имя автоматическим. В этом сеансе оно будет обновляться при смене класса.">Вернуть автоимя: ${escapeHTML(autoName)}</button>` : ''}
        </div>`;
    }).join('') : `<p class="muted">${item()?.result === 'negative' ? 'Отмечено: объектов нет.' : 'Пока нет рамок.'}</p>`;
    draw();
}

function point(event){const rect=$('canvas').getBoundingClientRect();return {x:Math.max(0,Math.min(item().width,(event.clientX-rect.left)/state.scale)),y:Math.max(0,Math.min(item().height,(event.clientY-rect.top)/state.scale))};}
function setTool(tool){state.tool=tool;$('draw-tool').classList.toggle('active',tool==='draw');$('select-tool').classList.toggle('active',tool==='select');$('canvas').style.cursor=tool==='draw'?'crosshair':'default';}
function removeBox(id){if(!state.task?.can_edit||state.busy||state.pendingSave)return;item().boxes=item().boxes.filter(b=>b.id!==id);item().result=item().boxes.length?'has_objects':'unmarked';state.selected=null;dirty();renderBoxes();}
$('canvas').addEventListener('pointerdown',event=>{if(!state.task?.can_edit||!state.image||state.busy||state.pendingSave)return;event.preventDefault();$('canvas').focus();const p=point(event);$('canvas').setPointerCapture(event.pointerId);if(state.tool==='draw'){state.gesture={kind:'draw',start:p,preview:{id:uuid(),xmin:p.x,ymin:p.y,xmax:p.x,ymax:p.y,label_id:state.drawLabel||taskLabels()[0].id}};}else{const boxes=item().boxes;let found;const selected=boxes.find(b=>b.id===state.selected);if(selected){const corners=[['nw',selected.xmin,selected.ymin],['ne',selected.xmax,selected.ymin],['sw',selected.xmin,selected.ymax],['se',selected.xmax,selected.ymax]];const corner=corners.find(c=>Math.hypot(c[1]-p.x,c[2]-p.y)<10/state.scale);if(corner){found=selected;state.gesture={kind:'resize',corner:corner[0],start:p,original:{...selected},box: selected};}}if(!found){found=[...boxes].reverse().find(b=>p.x>=b.xmin&&p.x<=b.xmax&&p.y>=b.ymin&&p.y<=b.ymax);state.gesture=found?{kind:'move',start:p,original:{...found},box:found}:null;}state.selected=found?.id||null;renderBoxes();}});
$('canvas').addEventListener('pointermove',event=>{const g=state.gesture;if(!g)return;const p=point(event);if(g.kind==='draw'){g.preview.xmin=Math.min(g.start.x,p.x);g.preview.ymin=Math.min(g.start.y,p.y);g.preview.xmax=Math.max(g.start.x,p.x);g.preview.ymax=Math.max(g.start.y,p.y);}else if(g.kind==='move'){const o=g.original,dx=Math.max(-o.xmin,Math.min(item().width-o.xmax,p.x-g.start.x)),dy=Math.max(-o.ymin,Math.min(item().height-o.ymax,p.y-g.start.y));Object.assign(g.box,{xmin:o.xmin+dx,xmax:o.xmax+dx,ymin:o.ymin+dy,ymax:o.ymax+dy});dirty();}else{const o=g.original,anchorX=g.corner.includes('w')?o.xmax:o.xmin,anchorY=g.corner.includes('n')?o.ymax:o.ymin;Object.assign(g.box,{xmin:Math.min(anchorX,p.x),xmax:Math.max(anchorX,p.x),ymin:Math.min(anchorY,p.y),ymax:Math.max(anchorY,p.y)});dirty();}draw();});
function endGesture(cancel=false){const g=state.gesture;if(!g)return;if(g.kind==='draw'&&!cancel&&g.preview.xmax-g.preview.xmin>=2&&g.preview.ymax-g.preview.ymin>=2){g.preview.name=uniqueAutomaticName(g.preview,item().boxes.length);state.autoNames.add(g.preview.id);item().boxes.push(g.preview);state.selected=g.preview.id;item().result='has_objects';$('negative').checked=false;dirty();}else if(g.kind!=='draw'){if(cancel||g.box.xmax-g.box.xmin<2||g.box.ymax-g.box.ymin<2)Object.assign(g.box,g.original);}state.gesture=null;renderBoxes();}
$('canvas').addEventListener('pointerup',()=>endGesture());$('canvas').addEventListener('pointercancel',()=>endGesture(true));
async function save(){const invalid=$('box-list').querySelector('input:invalid');if(invalid){invalid.reportValidity();return false;}if(!state.dirty)return true;if(state.busy)return false;setBusy(true);const current=item();if(!state.pendingSave)state.pendingSave={itemId:current.id,body:JSON.stringify({request_id:uuid(),expected_revision:current.revision,result:current.result,boxes:current.boxes})};$('negative').disabled=true;renderBoxes();renderDrawClasses();try{const response=await api(`/api/mvp/items/${state.pendingSave.itemId}/annotations`,{method:'PUT',body:state.pendingSave.body});Object.assign(current,response);state.pendingSave=null;dirty(false);$('conflict').hidden=true;notice('');return true;}catch(error){if(error.status){state.pendingSave=null;notice(error.message);}else notice('Ответ сервера не получен. Нажмите «Сохранить разметку» ещё раз, чтобы проверить сохранение. До этого редактирование приостановлено.');if(error.status===409)$('conflict').hidden=false;return false;}finally{setBusy(false);$('negative').disabled=!state.task.can_edit||!!state.pendingSave;renderBoxes();renderDrawClasses();}}
async function navigate(delta){if(await preserve()){state.index+=delta;await loadImage();}}
$('login-form').addEventListener('submit',async event=>{event.preventDefault();const form=event.currentTarget,button=form.querySelector('button');button.disabled=true;$('login-error').textContent='';try{await api('/auth/login',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(form)))});form.reset();await boot();}catch(error){$('login-error').textContent=error.status===401?'Проверьте почту и пароль.':error.message;}finally{button.disabled=false;}});
$('logout').onclick=async()=>{if(!await preserve())return;try{await api('/auth/logout',{method:'POST'});state.task=null;dirty(false);$('workspace').hidden=true;$('login').hidden=false;}catch(error){notice(error.message);}};
$('project').onchange=async event=>{const previous=state.project?.id;if(await preserve())await loadProject(event.target.value);else event.target.value=previous;};
$('task-list').onclick=event=>{const target=event.target.closest('[data-task]');if(target)openTask(target.dataset.task);};
$('back').onclick=$('tasks-nav').onclick=async()=>{if(await preserve())await loadProject(state.project.id);};
$('refresh').onclick=async()=>{if(state.dirty&&!confirm('Обновление заменит ваши несохранённые изменения данными с сервера. Продолжить?'))return;state.pendingSave=null;dirty(false);if(state.task)await openTask(state.task.id);else await loadProject(state.project.id);};
$('prev').onclick=()=>navigate(-1);$('next').onclick=()=>navigate(1);$('save').onclick=save;
$('draw-tool').onclick=()=>setTool('draw');$('select-tool').onclick=()=>setTool('select');$('delete-box').onclick=()=>removeBox(state.selected);
$('draw-class').onchange = event => { state.drawLabel = event.target.value; };
$('box-list').onclick = event => {
    const deletion = event.target.closest('[data-delete]');
    if (deletion) {
        removeBox(deletion.dataset.delete);
        return;
    }
    const auto = event.target.closest('[data-auto]');
    if (auto) {
        if (state.busy || state.pendingSave || !state.task.can_edit) return;
        const boxes = item().boxes;
        const box = boxes.find(box => box.id === auto.dataset.auto);
        box.name = uniqueAutomaticName(box, boxes.indexOf(box));
        state.autoNames.add(box.id);
        dirty();
        renderBoxes();
        return;
    }
    const select = event.target.closest('[data-select]');
    if (select) {
        state.selected = select.dataset.select;
        setTool('select');
        renderBoxes();
    }
};
$('box-list').oninput = event => {
    if (!event.target.matches('[data-name]') || state.busy || state.pendingSave || !state.task.can_edit) return;
    const input = event.target;
    input.setCustomValidity(textError(input.value));
    if (!input.validity.valid) {
        input.reportValidity();
        return;
    }
    const box = item().boxes.find(box => box.id === input.dataset.name);
    const name = input.value.trim();
    if (name) box.name = name;
    else delete box.name;
    state.autoNames.delete(box.id);
    dirty();
    draw();
};
$('box-list').onchange = event => {
    if (!event.target.matches('[data-label]') || state.busy || state.pendingSave || !state.task.can_edit) return;
    const boxes = item().boxes;
    const box = boxes.find(box => box.id === event.target.dataset.label);
    box.label_id = event.target.value;
    if (!box.name || state.autoNames.has(box.id)) box.name = uniqueAutomaticName(box, boxes.indexOf(box));
    dirty();
    renderBoxes();
};

$('negative').onchange=event=>{if(state.busy||state.pendingSave)return;if(event.target.checked&&item().boxes.length&&!confirm('Удалить рамки и отметить, что объектов нет?')){event.target.checked=false;return;}if(event.target.checked){item().boxes=[];state.selected=null;}item().result=event.target.checked?'negative':item().boxes.length?'has_objects':'unmarked';dirty();renderBoxes();};
$('task-actions').onclick=async event=>{if(event.target.id!=='submit-task'||state.actionBusy)return;state.actionBusy=true;event.target.disabled=true;if(!await preserve()){state.actionBusy=false;event.target.disabled=false;return;}try{await api(`/api/mvp/tasks/${state.task.id}/submit`,{method:'POST',body:JSON.stringify({request_id:uuid()})});await openTask(state.task.id);notice('Задача отправлена на проверку.');}catch(error){notice(error.message);}finally{state.actionBusy=false;const button=$('submit-task');if(button)button.disabled=false;}};
async function review(decision){if(state.actionBusy)return;const comment=$('review-comment').value.trim();if(decision==='return'&&!comment){notice('Добавьте комментарий, чтобы разметчик понял, что исправить.');$('review-comment').focus();return;}state.actionBusy=true;const buttons=[$('accept'),$('return')];buttons.forEach(b=>b.disabled=true);try{await api(`/api/mvp/tasks/${state.task.id}/review`,{method:'POST',body:JSON.stringify({request_id:uuid(),expected_task_revision:state.task.task_revision,decision,comment})});await openTask(state.task.id);notice(decision==='accept'?'Задача принята.':'Задача возвращена на доработку.');}catch(error){notice(error.message);}finally{state.actionBusy=false;buttons.forEach(b=>b.disabled=false);}}
$('accept').onclick=()=>review('accept');$('return').onclick=()=>review('return');
$('new-task').onclick = async () => {
    const form = $('import-form');
    form.reset();
    form.elements.object_name_template.setCustomValidity('');
    $('file-count').textContent = 'JPEG, PNG · до 20 файлов';
    $('import-error').textContent = '';
    for (const [field, role] of [['assignee_id', 'annotator'], ['reviewer_id', 'reviewer']]) {
        form.elements[field].innerHTML = '<option value="">Выберите участника</option>' + state.members
            .filter(member => member.role === role)
            .map(member => `<option value="${escapeHTML(member.id)}">${escapeHTML(member.full_name || member.email)}</option>`).join('');
    }
    $('task-classes').textContent = 'Загружаем классы проекта…';
    $('import-dialog').showModal();
    try {
        await loadSchemas();
        $('task-classes').textContent = 'Классы новой задачи: ' + state.schemas.at(-1).labels.map(label => label.name).join(', ');
    } catch (error) {
        $('task-classes').textContent = '';
        $('import-error').textContent = error.message;
    }
};
$('import-dialog').addEventListener('cancel', event => {
    if ($('import-dialog').dataset.uploading) event.preventDefault();
});
$('close-import').onclick = () => $('import-dialog').close();
$('import-form').elements.files.onchange = event => {
    $('file-count').textContent = `Выбрано файлов: ${event.target.files.length}`;
};
$('import-form').elements.object_name_template.oninput = event => {
    event.target.setCustomValidity(templateError(event.target.value));
};
$('import-form').onsubmit = async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const files = [...form.elements.files.files];
    const button = form.querySelector('button[type=submit]');
    const template = form.elements.object_name_template;
    template.setCustomValidity(templateError(template.value));
    if (!template.reportValidity()) return;
    if (files.length < 1 || files.length > 20) {
        $('import-error').textContent = 'Выберите от 1 до 20 изображений.';
        return;
    }
    if (files.some(file => !['image/jpeg', 'image/png'].includes(file.type))) {
        $('import-error').textContent = 'Поддерживаются только JPEG и PNG.';
        return;
    }
    if (form.elements.assignee_id.value === form.elements.reviewer_id.value) {
        $('import-error').textContent = 'Разметчик и проверяющий должны быть разными участниками.';
        return;
    }
    button.disabled = true;
    $('close-import').disabled = true;
    $('import-dialog').dataset.uploading = 'true';
    button.textContent = 'Загружаем снимки…';
    try {
        const task = await api(`/api/mvp/projects/${state.project.id}/tasks`, {method: 'POST', body: new FormData(form)});
        $('import-dialog').close();
        await openTask(task.id);
    } catch (error) {
        $('import-error').textContent = error.message;
    } finally {
        button.disabled = false;
        $('close-import').disabled = false;
        delete $('import-dialog').dataset.uploading;
        button.textContent = 'Создать задачу';
    }
};

async function loadSchemas() {
    const projectId = state.project.id;
    const schemas = await api(`/api/projects/${encodeURIComponent(projectId)}/label-schema-versions`);
    if (state.project.id !== projectId) throw new Error('Проект изменён. Откройте настройки снова.');
    if (!Array.isArray(schemas) || !schemas.length) throw new Error('В проекте пока нет классов. Добавьте классы перед созданием задачи.');
    state.schemas = schemas.sort((a, b) => a.version - b.version);
    return state.schemas;
}

function renderSchemaRows() {
    const locked = !!$('classes-dialog').dataset.saving;
    $('schema-rows').innerHTML = state.schemaDraft.map((label, index) => `
        <div class="schema-row">
            <label>Класс ${index + 1}<input data-schema-name="${index}" value="${escapeHTML(label.name)}" maxlength="100" required ${locked ? 'disabled' : ''}><span class="schema-id">ID: ${escapeHTML(label.id)}</span></label>
            <button type="button" class="text-button" data-remove-class="${index}" aria-label="Удалить класс ${index + 1}" ${locked || state.schemaDraft.length === 1 ? 'disabled' : ''}>×</button>
        </div>`).join('');
    $('add-class').disabled = locked || state.schemaDraft.length >= 100;
}

$('manage-classes').onclick = async () => {
    if (!await preserve()) return;
    $('classes-error').textContent = '';
    try {
        await loadSchemas();
        state.schemaDraft = state.schemas.at(-1).labels.map(label => ({...label}));
        $('class-preset').value = 'custom';
        renderSchemaRows();
        $('classes-dialog').showModal();
    } catch (error) {
        notice(error.message);
    }
};
$('close-classes').onclick = () => $('classes-dialog').close();
$('classes-dialog').addEventListener('cancel', event => {
    if ($('classes-dialog').dataset.saving) event.preventDefault();
});
$('schema-rows').oninput = event => {
    if (!event.target.matches('[data-schema-name]')) return;
    event.target.setCustomValidity(textError(event.target.value));
    state.schemaDraft[Number(event.target.dataset.schemaName)].name = event.target.value;
    $('class-preset').value = 'custom';
};
$('schema-rows').onclick = event => {
    const button = event.target.closest('[data-remove-class]');
    if (!button || $('classes-dialog').dataset.saving || state.schemaDraft.length <= 1) return;
    state.schemaDraft.splice(Number(button.dataset.removeClass), 1);
    $('class-preset').value = 'custom';
    renderSchemaRows();
};
$('add-class').onclick = () => {
    if (state.schemaDraft.length >= 100) return;
    state.schemaDraft.push({id: uuid(), name: ''});
    $('class-preset').value = 'custom';
    renderSchemaRows();
    $('schema-rows').querySelector('.schema-row:last-child input').focus();
};
$('class-preset').onchange = event => {
    const presets = {
        cattle: [{id: 'cattle', name: 'КРС'}],
        transport: [{id: 'car', name: 'Автомобиль'}, {id: 'bicycle', name: 'Велосипед'}, {id: 'bus', name: 'Автобус'}],
        objects: [{id: 'object', name: 'Объект'}]
    };
    const labels = presets[event.target.value];
    if (!labels) return;
    if (state.schemaDraft.some(label => label.name.trim()) && !confirm('Заменить текущий набор выбранным? Сохранённые задачи не изменятся.')) {
        event.target.value = 'custom';
        return;
    }
    state.schemaDraft = labels.map(label => ({
        id: state.schemaDraft.find(current => current.name === label.name)?.id || label.id,
        name: label.name
    }));
    renderSchemaRows();
};
$('classes-form').onsubmit = async event => {
    event.preventDefault();
    if ($('classes-dialog').dataset.saving) return;
    const labels = state.schemaDraft.map(label => ({id: label.id, name: label.name.trim()}));
    const invalidText = labels.map(label => textError(label.name)).find(Boolean);
    if (invalidText) {
        $('classes-error').textContent = invalidText;
        return;
    }
    if (labels.some(label => !label.name)) {
        $('classes-error').textContent = 'Укажите название каждого класса.';
        return;
    }
    if (new Set(labels.map(label => label.name.toLocaleLowerCase())).size !== labels.length) {
        $('classes-error').textContent = 'Названия классов должны различаться.';
        return;
    }
    const button = event.currentTarget.querySelector('button[type=submit]');
    button.disabled = true;
    $('close-classes').disabled = true;
    $('class-preset').disabled = true;
    $('classes-dialog').dataset.saving = 'true';
    renderSchemaRows();
    $('classes-error').textContent = '';
    try {
        const schema = await api(`/api/projects/${encodeURIComponent(state.project.id)}/label-schema-versions`, {
            method: 'POST', body: JSON.stringify({labels})
        });
        state.schemas.push(schema);
        $('classes-dialog').close();
        notice('Классы сохранены. Они будут использоваться в новых задачах.');
    } catch (error) {
        $('classes-error').textContent = error.message;
    } finally {
        delete $('classes-dialog').dataset.saving;
        button.disabled = false;
        $('close-classes').disabled = false;
        $('class-preset').disabled = false;
        renderSchemaRows();
    }
};
window.addEventListener('resize',resizeCanvas);window.addEventListener('beforeunload',event=>{if(state.dirty){event.preventDefault();event.returnValue='';}});
document.addEventListener('keydown',event=>{if(/INPUT|TEXTAREA|SELECT/.test(event.target.tagName)||event.target.isContentEditable||$('import-dialog').open||$('classes-dialog').open)return;if(!state.task)return;if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='s'){event.preventDefault();save();}else if(state.task.can_edit){if(event.key.toLowerCase()==='b')setTool('draw');if(event.key.toLowerCase()==='v')setTool('select');if(['Delete','Backspace'].includes(event.key)&&state.selected){event.preventDefault();removeBox(state.selected);}if(event.key==='Escape'){endGesture(true);state.selected=null;renderBoxes();}}});
$('backup').onclick=()=>{const blob=new Blob([JSON.stringify({task_id:state.task.id,...item()},null,2)],{type:'application/json'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='annotation-studio-'+item().id+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
boot();
