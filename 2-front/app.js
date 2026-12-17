const $ = id => document.getElementById(id);
const menu = [
    ['工作总览',['系统概况']],
    ['项目管理',['项目列表','新建项目']],
    ['资料管理',['导入材料','来源清单']],
    ['检索研判',['查询分析','查询扩展']],
    ['证据矩阵',['证据列表','来源覆盖','去重记录']],
    ['冲突复核',['冲突清单','复核统计']],
    ['质量评估',['指标概览','信息缺口']],
    ['报告中心',['当前报告','历史记录']],
    ['用户信息管理',['个人信息','修改账号密码']]
];
let token = sessionStorage.getItem('em_token') || '';
let user = null;
let captcha_id = '';
let register = false;
let projects = [];
let project = null;
let analysis_id = null;
let result = null;
let module_index = 0;
let action_index = 0;
let original = false;
let render_version = 0;
let message_timer;
function escape_html(value) {
    return String(value ?? '').replace(/[&<>"']/g, x => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
}
function show_message(message) {
    $('toast').textContent = message;
    $('toast').hidden = false;
    clearTimeout(message_timer);
    message_timer = setTimeout(() => $('toast').hidden = true, 3500);
}
// 前端接口统一从这里发请求，登录令牌也在这里带上。
async function call_api(path, body) {
    const options = {headers:{'Authorization':'Bearer '+token}};
    if (body !== undefined) {
        options.method = 'POST';
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
    }
    // 后端返回错误时把原因带回页面，不在这里悄悄吞掉。
    const response = await fetch('/api/'+path,options);
    if (!response.ok) {
        const data = await response.json();
        throw Error(data.error || '操作失败');
    }
    return response.json();
}
async function refresh_captcha() {
    const data = await call_api('captcha');
    captcha_id = data.id;
    $('captchaImg').src = data.image;
    $('captcha').value = '';
}
function set_auth_mode(flag) {
    register = flag;
    $('loginTab').classList.toggle('active',!flag);
    $('registerTab').classList.toggle('active',flag);
    $('authTitle').textContent = flag ? '创建新账号' : '欢迎回来';
    $('authSubmit').textContent = flag ? '注册账号' : '登录系统';
    $('againWrap').hidden = !flag;
    $('again').required = flag;
    $('password').autocomplete = flag ? 'new-password' : 'current-password';
    $('authError').textContent = '';
    refresh_captcha().catch(e => $('authError').textContent = e.message);
}
$('loginTab').onclick = () => set_auth_mode(false);
$('registerTab').onclick = () => set_auth_mode(true);
$('refreshCode').onclick = () => refresh_captcha().catch(e => show_message(e.message));
$('authForm').onsubmit = async event => {
    event.preventDefault();
    $('authSubmit').disabled = true;
    try {
        if (register && $('password').value !== $('again').value) throw Error('两次密码不一致');
        const data = await call_api(register ? 'register' : 'login',{name:$('username').value,password:$('password').value,captcha_id,captcha:$('captcha').value});
        if (register) {
            set_auth_mode(false);
            show_message('注册成功，请登录');
        } else {
            token = data.token;
            sessionStorage.setItem('em_token',token);
            await enter_workspace(data.user);
        }
    } catch(e) {
        $('authError').textContent = e.message;
        await refresh_captcha().catch(() => {});
    } finally {
        $('authSubmit').disabled = false;
    }
};
// 登录成功后加载项目，再显示工作台。
async function enter_workspace(who) {
    user = who;
    $('login').hidden = true;
    $('work').hidden = false;
    $('userName').textContent = user.name + (user.role === 'admin' ? ' · 管理员' : '');
    original = (await call_api('health')).original;
    await load_projects();
    module_index = 0;
    action_index = 0;
    await render_page();
}
$('logout').onclick = async () => {
    await call_api('logout',{}).catch(() => {});
    sessionStorage.removeItem('em_token');
    location.reload();
};
async function load_projects(want) {
    projects = await call_api('projects');
    // 先保留当前选择；项目不存在时再回到列表第一项。
    const next = projects.find(p => p.id === Number(want ?? project?.id)) || projects[0] || null;
    // 换了项目就清掉旧分析，不能把上一个项目的结果带过来。
    if (next?.id !== project?.id) {
        analysis_id = null;
        result = null;
    }
    project = next;
    $('projectSelect').innerHTML = projects.length ? projects.map(p => `<option value="${p.id}">${escape_html(p.title)}</option>`).join('') : '<option>暂无项目</option>';
    if (project) $('projectSelect').value = project.id;
}
$('projectSelect').onchange = async () => {
    try {
        await load_projects($('projectSelect').value);
        await render_page();
    } catch(e) { show_message(e.message);
        }
};
function get_operations() {
    const values = [...menu[module_index][1]];
    if (module_index === 8 && user.role === 'admin') values.push('全部用户','演示数据导入');
    return values;
}
function render_navigation() {
    $('moduleList').innerHTML = menu.map((m,i) => `<button class="nav-btn ${i===module_index?'active':''}" data-m="${i}">
        <span>${String(i+1).padStart(2,'0')}</span>${m[0]}</button>`).join('');
    $('opList').innerHTML = get_operations().map((name,i) => `<button class="nav-btn ${i===action_index?'active':''}" data-o="${i}">${name}</button>`).join('');
    $('moduleList').querySelectorAll('button').forEach(b => b.onclick = () => switch_page(Number(b.dataset.m),0));
    $('opList').querySelectorAll('button').forEach(b => b.onclick = () => switch_page(module_index,Number(b.dataset.o)));
    $('crumb').textContent = '工作空间 / '+menu[module_index][0];
    $('pageTitle').textContent = get_operations()[action_index];
}
function switch_page(m,o=0) {
    module_index = m;
    action_index = o;
    render_page().catch(e => show_message(e.message));
}
for (const [id,cls] of [['toggleModules','hide-modules'],['toggleOps','hide-ops']]) {
    $(id).onclick = () => {
        const hidden = $('workspace').classList.toggle(cls);
        $(id).textContent = hidden ? '›' : '‹';
        $(id).title = hidden ? '展开菜单' : '收起菜单';
    };
}
function make_panel(title,html) {
    return `<section class="panel">
        <h3>${title}</h3>${html}</section>`;
}
function make_empty(message) {
    return `<div class="empty">${escape_html(message)}</div>`;
}
function make_table(head,rows) {
    return rows.length ? `<div class="table-wrap">
        <table>
        <thead>
        <tr>${head.map(h=>`<th>${h}</th>`).join('')}</tr>
        </thead>
        <tbody>${rows.map(row=>`<tr>${row.map(cell=>`<td>${cell}</td>`).join('')}</tr>`).join('')}</tbody>
        </table>
        </div>` : make_empty('暂无记录');
}
function make_stats(rows) {
    return `<div class="grid">${rows.map(([name,value])=>`<div class="stat"><span class="muted">${escape_html(name)}</span><b>${escape_html(value)}</b></div>`).join('')}</div>`;
}
function bind_button(id, fn) {
    if ($(id)) $(id).onclick = async event => {
        const button = event.currentTarget;
        button.disabled = true;
        try { await fn();
            } catch(e) { show_message(e.message);
            }
        finally { button.disabled = false;
            }
    };
}
// 表格里的操作按钮也走统一的异常处理。
function bind_row_actions(cls, fn) {
    $('view').querySelectorAll('.'+cls).forEach(b => b.onclick = async () => {
        b.disabled = true;
        try { await fn(b);
            } catch(e) { show_message(e.message);
            }
        finally { b.disabled = false;
            }
    });
}
async function load_latest_result() {
    if (!project || result) return;
    const runs = await call_api('runs?project='+project.id);
    if (runs.length) {
        const r = await call_api('result?id='+runs[0].id);
        analysis_id = r.id;
        result = r.payload;
    }
}
// 页面入口负责菜单、状态和当前模块分发。
async function render_page() {
    const ticket = ++render_version;
    render_navigation();
    $('view').innerHTML = '<div class="panel muted">正在读取本地数据…</div>';
    if (module_index>=3 && module_index<=7) await load_latest_result();
    if (ticket!==render_version) return;
    if (!project && module_index>=2 && module_index<=7) {
        $('view').innerHTML = make_panel('尚未创建项目',make_empty('请先创建项目，再导入资料或开展分析。')+'<button id="newProject" class="primary">新建项目</button>');
        bind_button('newProject',()=>switch_page(1,1));
        return;
    }
    const handlers = [render_overview,render_project_page,render_source_page,render_search_page,render_evidence_page,render_conflict_page,render_quality_page,render_report_page,render_account_page];
    await handlers[module_index](ticket);
}
// 总览只展示当前项目和下一步要做的事。
async function render_overview() {
    const totalSources = projects.reduce((a,p)=>a+p.source_count,0);
    const totalRuns = projects.reduce((a,p)=>a+p.run_count,0);
    if (!projects.length) {
        $('view').innerHTML =
            make_panel('开始使用 EvidenceMatrix',
                '<p>先创建一个研判项目，再导入需要核对的材料。系统会保留来源、证据片段、候选差异和人工复核记录。</p>'+ 
                '<div class="action-grid">'+
                '<div class="action-card"><span class="step-no">01</span><b>创建项目</b><p>为本次核验任务命名，写明核验范围。</p><button id="newProject" class="primary">创建第一个项目</button></div>'+ 
                '<div class="action-card"><span class="step-no">02</span><b>导入材料</b><p>支持 TXT、MD、CSV、JSON、Office 文档等格式。</p><button class="outline" disabled>创建项目后使用</button></div>'+ 
                '<div class="action-card"><span class="step-no">03</span><b>开展研判</b><p>输入具体问题，检索相关证据并识别差异。</p><button class="outline" disabled>导入材料后使用</button></div>'+ 
                '</div>');
        bind_button('newProject',()=>switch_page(1,1));
        return;
    }
    const active = project;
    const sourceCount = active?.source_count || 0;
    const runCount = active?.run_count || 0;
    const stage = sourceCount===0 ? '等待导入材料' : runCount===0 ? '材料已就绪，等待研判' : '已有研判记录';
    const nextLabel = sourceCount===0 ? '导入材料' : runCount===0 ? '开始检索研判' : '查看最近报告';
    const nextAction = sourceCount===0 ? 'openSources' : runCount===0 ? 'openSearch' : 'openReport';
    $('view').innerHTML =
        make_panel('工作概况',make_stats([['项目数量',projects.length],['来源材料',totalSources],['分析记录',totalRuns],['当前项目状态',stage]]))+
        make_panel('当前项目',`<div class="project-summary">
        <div>
        <h3>${escape_html(active?.title || '请选择项目')}</h3>
        <p class="muted">${escape_html(active?.detail || '尚未填写项目说明')}</p>
        <div class="progress-track">
        <i style="width:${sourceCount===0?12:runCount===0?58:100}%">
        </i>
        </div>
        <p class="small muted">材料 ${sourceCount} 份 · 分析 ${runCount} 次</p>
        </div>
        <div class="project-next">
        <span class="pill">下一步</span>
        <b>${nextLabel}</b>
        <button id="${nextAction}" class="primary">${nextLabel}</button>
        </div>
        </div>`)+
        make_panel('最近项目',make_table(['项目名称','材料数量','分析次数','创建时间','操作'],projects.slice(0,6).map(p=>[escape_html(p.title),p.source_count,p.run_count,escape_html(p.created),`<button class="open-p" data-id="${p.id}">切换到此项目</button>`])))+
        make_panel('研判流程',`<div class="action-grid compact">
            <div class="action-card">
        <span class="step-no">01</span>
        <b>资料管理</b>
        <p>导入、查看和维护原始材料。</p>
        <button class="outline jump" data-go="2">打开资料管理</button>
        </div>
            <div class="action-card">
        <span class="step-no">02</span>
        <b>检索研判</b>
        <p>输入问题，获取相关证据和候选差异。</p>
        <button class="outline jump" data-go="3">打开检索研判</button>
        </div>
            <div class="action-card">
        <span class="step-no">03</span>
        <b>证据与复核</b>
        <p>查看来源片段，逐项核对候选冲突。</p>
        <button class="outline jump" data-go="4">查看证据矩阵</button>
        </div>
            <div class="action-card">
        <span class="step-no">04</span>
        <b>质量与报告</b>
        <p>检查指标、信息缺口并导出结果。</p>
        <button class="outline jump" data-go="6">查看质量评估</button>
        </div>
        </div>`);
    bind_button('openSources',()=>switch_page(2,0));
    bind_button('openSearch',()=>switch_page(3,0));
    bind_button('openReport',()=>switch_page(7,0));
    bind_row_actions('open-p',async b=>{await load_projects(b.dataset.id);
        await render_page();
        });
    bind_row_actions('jump',b=>switch_page(Number(b.dataset.go),0));
}
async function render_project_page() {
    if (action_index===1) {
        $('view').innerHTML = make_panel('新建证据项目', `
            <label>项目名称
                <input id="pTitle" maxlength="100" placeholder="例如：活动通知一致性核验">
            </label>
            <label>项目说明
                <textarea id="pDetail" placeholder="记录需要核对的内容及范围"></textarea>
            </label>
            <button class="primary" id="saveProject">创建项目</button>
        `);
        bind_button('saveProject',async()=>{const p=await call_api('projects',{title:$('pTitle').value,detail:$('pDetail').value});
            await load_projects(p.id);
            show_message('项目创建成功');
            switch_page(2);
            });
        return;
    }
    $('view').innerHTML = make_panel('项目管理',make_table(['项目','说明','材料/分析','操作'],projects.map(p=>[escape_html(p.title),escape_html(p.detail),`${p.source_count} / ${p.run_count}`,`<div class="row">
        <button class="open-p" data-id="${p.id}">打开</button>
        <button class="edit-p" data-id="${p.id}">修改</button>
        <button class="del-p danger" data-id="${p.id}">删除</button>
        </div>`])));
    bind_row_actions('open-p',async b=>{await load_projects(b.dataset.id);
        switch_page(2,1);
        });
    bind_row_actions('edit-p',async b=>{const p=projects.find(x=>x.id===Number(b.dataset.id));
        const title=prompt('项目名称',p.title);
        if(title===null)return;
        const detail=prompt('项目说明',p.detail);
        if(detail===null)return;
        await call_api('project_update',{id:p.id,title,detail});
        await load_projects();
        await render_page();
        });
    bind_row_actions('del-p',async b=>{if(!confirm('删除该项目及其所有资料和记录？'))return;
        await call_api('project_delete',{id:b.dataset.id});
        await load_projects();
        await render_page();
        });
}
async function read_file_base64(file) {
    return new Promise((resolve,reject)=>{const reader=new FileReader();
        reader.onload=()=>resolve(String(reader.result).split(',')[1]);
        reader.onerror=reject;
        reader.readAsDataURL(file);
        });
}
// 资料页处理本地文件导入和来源清单。
async function render_source_page(ticket) {
    if (action_index===0) {
        $('view').innerHTML =
            make_panel('文件导入', `
                <p class="muted">支持 TXT、MD、CSV、JSON、HTML、DOCX、XLSX、PPTX；PDF 需要可选组件。单份不超过 8MB。</p>
                <label>选择本地文件
                    <input type="file" id="files" multiple accept=".txt,.md,.csv,.json,.html,.htm,.docx,.xlsx,.pptx,.pdf,.log,.tsv">
                </label>
                <button class="primary" id="upload">导入所选文件</button>
                <p id="uploadStatus" class="muted"></p>
            `)
            + make_panel('手动录入来源', `
                <label>来源名称
                    <input id="sTitle" placeholder="材料标题或公开网页地址">
                </label>
                <label>来源正文
                    <textarea id="sText" placeholder="粘贴待核验的原始文字"></textarea>
                </label>
                <button id="saveText" class="primary">保存来源</button>
            `);
        bind_button('upload',async()=>{const files=Array.from($('files').files);
            if(!files.length)throw Error('请选择文件');
            let ok=0;
            const errors=[];
            for(const f of files){try{if(f.size>8*1024*1024)throw Error('文件过大');
                    await call_api('sources',{project:project.id,title:f.name,file:await read_file_base64(f)});
                    ok++;
                    }catch(e){errors.push(f.name+'：'+e.message);
                    }}await load_projects();
            $('uploadStatus').textContent=`成功 ${ok} 份。`+errors.join('；');
            show_message('导入完成');
            });
        bind_button('saveText',async()=>{await call_api('sources',{project:project.id,title:$('sTitle').value,text:$('sText').value});
            await load_projects();
            show_message('已保存');
            switch_page(2,1);
            });
        return;
    }
    // 列表取回来后还会检查页面编号，避免旧结果画到别的页面。
    const sources=await call_api('sources?project='+project.id);
    if(ticket!==render_version)return;
    $('view').innerHTML=make_panel('来源材料清单',make_table(['来源','字符数','指纹','操作'],sources.map(s=>[escape_html(s.title),s.text.length,escape_html(s.fingerprint.slice(0,14))+'…',`<button class="read-s" data-id="${s.id}">预览</button> <button class="del-s danger" data-id="${s.id}">删除</button>`])))+ '<div id="sourcePreview"></div>';
    bind_row_actions('read-s',b=>{const s=sources.find(x=>x.id===Number(b.dataset.id));
        $('sourcePreview').innerHTML=make_panel(escape_html(s.title),`<pre>${escape_html(s.text)}</pre>`);
        });
    bind_row_actions('del-s',async b=>{if(!confirm('删除该来源？已保存的历史报告不会改变。'))return;
        await call_api('source_delete',{project:project.id,id:b.dataset.id});
        await load_projects();
        await render_page();
        });
}
// 检索页收集问题和分析参数。
async function render_search_page() {
    if (action_index===1) {
        const e=result?.expansion;
        $('view').innerHTML=e?make_panel('查询拆解与扩展',`<p>${escape_html(result.query)}</p>
        <h3>检索词</h3>
        <p>${(e.terms||[]).map(x=>`<span class="pill">${escape_html(x)}</span> `).join('')}</p>
        <h3>扩展词</h3>
        <p>${(e.expanded_terms||[]).map(x=>`<span class="pill">${escape_html(x)}</span> `).join('')||'无'}</p>
        <h3>子问题</h3>
        <p>${escape_html((e.subquestions||[]).join('；'))}</p>`):make_panel('查询扩展',make_empty('完成一次检索后显示查询扩展结果。'));
        return;
    }
    $('view').innerHTML=make_panel('检索条件',`<label>研判问题<textarea id="query" placeholder="例如：核验活动报名截止日期、参与人数及经费金额">${escape_html(result?.query||'')}</textarea>
        </label>
        <div class="grid">
        <label>证据保留数量<input id="topK" type="number" min="1" max="50" value="20">
        </label>
        <label>分析引擎<select id="engine">
        <option value="local">基础本地分析</option>
        <option value="original" ${original?'selected':'disabled'}>仓库原版指标引擎 ${original?'':'（未同步）'}</option>
        </select>
        </label>
        </div>
        <label>公开网页（原版引擎可用时）<textarea id="urls" placeholder="每行一个 HTTP/HTTPS URL" disabled>
        </textarea>
        </label>
        <button id="runSearch" class="primary">开始检索与冲突识别</button>
        <p id="runStatus" class="muted">
        </p>`)+(result?make_panel('最近分析结果',make_stats([['证据',result.evidence.length],['候选冲突',result.conflicts.length],['质量分',result.overall_score]])):'');
    $('engine').onchange=()=>{$('urls').disabled=$('engine').value!=='original';
        };
    $('engine').onchange();
    bind_button('runSearch',async()=>{const pid=project.id;
        $('runStatus').textContent='正在处理材料，请勿重复提交。';
        try{const data=await call_api('run',{project:pid,query:$('query').value,top_k:$('topK').value,mode:$('engine').value,urls:$('urls').value});
            if(project?.id!==pid)return;
            analysis_id=data.id;
            result=data.payload;
            await load_projects();
            show_message('分析完成');
            switch_page(4);
            }catch(e){$('runStatus').textContent=e.message;
            throw e;
            }});
}
// 没有分析结果时先引导去检索，不显示空壳页面。
function ensure_result() {
    if(result)return false;
    $('view').innerHTML=make_panel('暂无分析结果',make_empty('请先完成一次检索研判。')+'<button id="startRun" class="primary">前往检索</button>');
    bind_button('startRun',()=>switch_page(3));
    return true;
}
async function render_evidence_page() {
    if(ensure_result())return;
    if(action_index===1){const counts={};
        for(const e of result.evidence)counts[e.source_title]=(counts[e.source_title]||0)+1;
        $('view').innerHTML=make_panel('来源覆盖分布',Object.entries(counts).map(([k,v])=>`<p>${escape_html(k)} · ${v} 条</p>
        <div class="bar">
        <i style="width:${v/Math.max(1,result.evidence.length)*100}%">
        </i>
        </div>`).join('')||make_empty('没有相关证据'));
        return;
        }
    if (action_index === 2) {
        $('view').innerHTML = make_panel(
            '去重记录',
            result.engine.includes('原版')
                ? '<p class="muted">原版结果未单独输出逐条去重日志，相关指标请查看质量评估。</p>'
                : make_table(
                    ['保留片段', '重复片段', '来源'],
                    (result.duplicates || []).map(item => [
                        escape_html(item.kept),
                        escape_html(item.duplicate),
                        escape_html(item.source)
                    ])
                )
        );
        return;
        }
    $('view').innerHTML=make_panel('证据矩阵',`<p class="muted">${escape_html(result.engine)} · ${result.evidence.length} 条证据 · 按相关程度排序</p>
        <label>筛选证据<input id="filterEvidence" placeholder="输入来源或证据关键词">
        </label>
        <div id="evidenceTable">
        </div>`);
    const draw_page=()=>{const q=$('filterEvidence').value.toLowerCase();
        $('evidenceTable').innerHTML=make_table(['来源 / 片段','得分','原文证据'],result.evidence.filter(e=>(e.source_title+' '+e.text).toLowerCase().includes(q)).map(e=>[`${escape_html(e.source_title)}<br>
        <span class="muted small">${escape_html(e.chunk_id)} · ${escape_html(e.locator||'')}</span>`,escape_html(e.score),escape_html(e.text)]));
        };
    $('filterEvidence').oninput=draw_page;
    draw_page();
}
async function render_conflict_page() {
    if(ensure_result())return;
    if(action_index===1){const states=['待复核','确认冲突','口径差异','已排除','已解释'];
        $('view').innerHTML=make_panel('人工复核统计',make_stats(states.map(s=>[s,result.conflicts.filter(c=>(c.status||'待复核')===s).length])));
        return;
        }
    $('view').innerHTML=make_panel('候选差异清单',`<p class="muted">差异是待核实线索，不代表已经判定某份材料错误。</p>`+(result.conflicts.length?'':make_empty('未识别到达到规则条件的候选差异。')))+result.conflicts.map((c,i)=>make_panel(`${escape_html(c.conflict_id)} <span class="pill">${escape_html(c.kind)}</span> ${escape_html(c.subject)}`,`<div class="grid">
        <div>
        <b>证据 A · ${escape_html(c.left.source_id)} / ${escape_html(c.left.chunk_id)}</b>
        <p class="quote">${escape_html(c.left.quote||c.left.text)}</p>
        </div>
        <div>
        <b>证据 B · ${escape_html(c.right.source_id)} / ${escape_html(c.right.chunk_id)}</b>
        <p class="quote">${escape_html(c.right.quote||c.right.text)}</p>
        </div>
        </div>
        <p class="muted">${escape_html(c.explanation)}</p>
        <label>复核结论<select id="state${i}">${['待复核','确认冲突','口径差异','已排除','已解释'].map(s=>`<option ${s===(c.status||'待复核')?'selected':''}>${s}</option>`).join('')}</select>
        </label>
        <label>复核说明<textarea id="note${i}">${escape_html(c.note||'')}</textarea>
        </label>
        <button class="primary review" data-index="${i}">保存复核</button>`)).join('');
    bind_row_actions('review',async b=>{const i=Number(b.dataset.index);
        const data=await call_api('review',{id:analysis_id,conflict:result.conflicts[i].conflict_id,status:$('state'+i).value,note:$('note'+i).value});
        result=data.payload;
        show_message('复核已保存');
        });
}
async function render_quality_page() {
    if(ensure_result())return;
    if(action_index===1){$('view').innerHTML=make_panel('信息缺口及告警',(result.gaps||[]).concat(result.warnings||[]).map(x=>`<p class="quote">${escape_html(x)}</p>`).join('')||make_empty('当前未发现结构性缺口，不代表所有事实均已证实。'));
        return;
        }
    $('view').innerHTML=make_panel('研判质量',make_stats([['综合质量分',result.overall_score],['指标数量',result.metrics.length],['置信等级',result.confidence_label]])+`<p class="muted">${escape_html(result.engine)}。质量分不等于事实真实性概率。</p>`)+make_panel('指标明细',make_table(['编号','指标','分类','得分','权重'],result.metrics.map(m=>[escape_html(m.id),escape_html(m.name),escape_html(m.category_zh),`${escape_html(m.score)}<div class="bar">
        <i style="width:${Math.max(0,Math.min(100,Number(m.score)||0))}%">
        </i>
        </div>`,escape_html(m.weight)])));
}
// 报告下载沿用当前项目和分析记录。
async function export_report(format='md') {
    const id=analysis_id;
    const response=await fetch('/api/export?format='+encodeURIComponent(format)+(id?'&id='+id:''),{headers:{Authorization:'Bearer '+token}});
    if(!response.ok)throw Error((await response.json()).error);
    const url=URL.createObjectURL(await response.blob());
    const a=document.createElement('a');
    a.href=url;
    a.download=id?`EvidenceMatrix_${id}.${format}`:'EvidenceMatrix_overview.json';
    a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
}
$('download').onclick=async()=>{try{await load_latest_result();
        await export_report();
        }catch(e){show_message(e.message);
        }};
async function render_report_page(ticket) {
    if(action_index===1){const records=await call_api('runs?project='+project.id);
        if(ticket!==render_version)return;
        $('view').innerHTML=make_panel('历史分析记录',make_table(['编号','查询','生成时间','操作'],records.map(r=>[r.id,escape_html(r.query),escape_html(r.created),`<button class="read-r" data-id="${r.id}">查看</button> <button class="del-r danger" data-id="${r.id}">删除</button>`])));
        bind_row_actions('read-r',async b=>{const r=await call_api('result?id='+b.dataset.id);
            analysis_id=r.id;
            result=r.payload;
            switch_page(7,0);
            });
        bind_row_actions('del-r',async b=>{if(!confirm('删除此分析记录？'))return;
            await call_api('run_delete',{id:b.dataset.id});
            if(analysis_id===Number(b.dataset.id)){analysis_id=null;
                result=null;
                }await load_projects();
            await render_page();
            });
        return;
        }
    if(ensure_result())return;
    $('view').innerHTML=make_panel('当前研判报告',`<h2>${escape_html(project.title)}</h2>
        <p>${escape_html(result.query)}</p>
        <p class="muted">${escape_html(result.generated_at)} · ${escape_html(result.engine)}</p>${make_stats([['证据数量',result.evidence.length],['候选差异',result.conflicts.length],['综合质量',result.overall_score]])}<div class="row">
        <button id="md" class="primary">下载 Markdown 报告</button>
        <button id="json">下载 JSON 报告</button>
        <button id="csv">下载证据 CSV</button>
        </div>`)+make_panel('证据摘要',result.evidence.slice(0,5).map(e=>`<p class="quote">${escape_html(e.source_title)} · ${escape_html(e.chunk_id)}<br>${escape_html(e.text)}</p>`).join('')||make_empty('无相关证据'))+make_panel('冲突复核摘要',make_table(['差异','主题','状态','说明'],result.conflicts.map(c=>[escape_html(c.conflict_id),escape_html(c.subject),escape_html(c.status||'待复核'),escape_html(c.note||'')])));
    for(const f of ['md','json','csv'])bind_button(f,()=>export_report(f));
}
async function render_account_page(ticket) {
    if(action_index===0){$('view').innerHTML=make_panel('账号信息',make_table(['项目','内容'],[['用户账号',escape_html(user.name)],['账号类型',user.role==='admin'?'管理员':'普通用户'],['本地项目',projects.length]]));
        return;
        }
    if(action_index===1){$('view').innerHTML=make_panel('修改账号密码',user.role==='admin'?make_empty('固定管理员账号与密码不可修改。'):`<label>新账号<input id="newName" value="${escape_html(user.name)}">
        </label>
        <label>原密码<input id="oldPwd" type="password">
        </label>
        <label>新密码（不修改可留空）<input id="newPwd" type="password">
        </label>
        <button id="saveAccount" class="primary">保存修改</button>`);
        bind_button('saveAccount',async()=>{await call_api('account',{name:$('newName').value,old:$('oldPwd').value,password:$('newPwd').value});
            user=await call_api('me');
            $('userName').textContent=user.name;
            show_message('已修改');
            switch_page(8);
            });
        return;
        }
    if(user.role!=='admin')return;
    if (action_index === 3) {
        $('view').innerHTML = make_panel('管理员演示数据导入', `
            <p>导入来自国家统计局、教育部公开统计公报及公告的整理摘录。共 5 个核验项目、50 份材料，每个项目自动生成 3 条历史检索记录。</p>
            <div class="grid">
                <div class="stat"><span>演示项目</span><b>5 个</b></div>
                <div class="stat"><span>公开资料摘录</span><b>50 份</b></div>
                <div class="stat"><span>历史检索</span><b>15 条</b></div>
            </div>
            <p class="muted">资料保留发布机构、发布日期和原文链接；数据均为已发布的历史统计，不使用虚构单位或未来日期。仅管理员可导入。普通用户看不到管理员的演示项目和记录。重复导入会检查资料版本，不会重复添加相同历史记录；旧版演示资料会更新为本版公开资料。</p>
            <button id="demo" class="primary">导入 50 份公开资料及 15 条历史记录</button>
            <p id="demoStatus" class="muted"></p>
        `);
        bind_button('demo',async()=>{const d=await call_api('demo',{});
            await load_projects(d.ids[0]);
            $('demoStatus').textContent=`已准备 ${d.project_count} 个项目、${d.material_count} 份资料；每个项目有 3 条历史检索记录（共 15 条）。可通过顶部项目选择器切换查看。`;
            show_message('50 份公开资料与 15 条历史检索记录已就绪');
            switch_page(7,1);
            });
        return;
        }
    const list=await call_api('admin/users');
    if(ticket!==render_version)return;
    $('view').innerHTML=make_panel('全部用户',make_table(['账号','角色','项目数量','注册时间','操作'],list.map(u=>[escape_html(u.name),escape_html(u.role==='admin'?'管理员':'普通用户'),u.project_count,escape_html(u.created),u.role==='admin'?'固定账号':`<button class="edit-u" data-id="${u.id}">修改 / 重置密码</button> <button class="del-u danger" data-id="${u.id}">删除</button>`])));
    bind_row_actions('edit-u',async b=>{const u=list.find(x=>x.id===Number(b.dataset.id));
        const name=prompt('账号',u.name);
        if(name===null)return;
        const password=prompt('新密码（留空保留原密码）','');
        if(password===null)return;
        await call_api('admin/update',{id:u.id,name,password});
        show_message('已修改');
        await render_page();
        });
    bind_row_actions('del-u',async b=>{if(!confirm('删除用户及全部项目、资料和记录？'))return;
        await call_api('admin/delete',{id:b.dataset.id});
        show_message('已删除');
        await render_page();
        });
}
if(token)call_api('me').then(enter).catch(()=>{sessionStorage.removeItem('em_token');
    token='';
    set_auth_mode(false);
    });
else set_auth_mode(false);
