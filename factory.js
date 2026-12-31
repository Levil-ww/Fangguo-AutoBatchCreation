// Isolated Qt WebEngine application world.
function fangguoPage(cmd) {
  // 硬闸：只有真实提交路径显式带 allowSubmit 才允许按「审核并生成批次」，页面层无法在模拟态误点。
  if(cmd.op==="submit"&&cmd.allowSubmit!==true)return {error:"未获得提交授权，已阻止审核并生成批次"};
  let restoring=false;
  function checkStop(){
    if(!restoring && cmd.stopKey && globalThis[cmd.stopKey])throw new Error("已停止");
  }
  const sleep=async ms=>{
    await new Promise(resolve=>setTimeout(resolve,ms));
    checkStop();
  };
  const all=(q,root=document)=>Array.from(root.querySelectorAll(q)).filter(e=>e.getClientRects().length&&getComputedStyle(e).visibility!=="hidden");
  const text=e=>(e?.innerText||"").trim();
  const fail=m=>{throw new Error(m)};
  const one=(els,msg)=>els.length===1?els[0]:fail(msg);
  const wait=async(fn,msg,limit=6500)=>{
    const end=Date.now()+limit;
    do{const value=fn();if(value)return value;await sleep(100)}while(Date.now()<end);
    fail(msg);
  };
  const reviewEditor=()=>one(all(".el-date-editor").filter(e=>e.parentElement.innerText.includes("推单日期")),"请展开筛选区并选择推单日期");
  function sessionFactory(){
    if(location.origin!=="https://fangguo.com"||!location.pathname.startsWith("/factory/"))fail("请返回方果订单审核页");
    const t=document.body.innerText;
    if(/密码登录|扫码登录|登录已失效/.test(t))fail("登录已失效");
    if(!t.includes("批次管理")||!t.includes("订单审核"))fail("审核页菜单未就绪");
    const factory=t.slice(0,300).match(/[（(]\s*(\d+)\s*[）)]/)?.[1];
    if(!factory)fail("无法确认工厂编号，请展开左侧菜单");
    return factory;
  }
  function info(){
    if(location.pathname!=="/factory/usual/orderReview")fail("请返回方果订单审核页");
    const factory=sessionFactory();
    const editor=reviewEditor();
    const dates=all("input",editor).map(e=>e.value.trim());
    if(dates.length!==2||dates.some(s=>!/^20\d\d-\d\d-\d\d \d\d:\d\d:\d\d$/.test(s))||dates[0]>dates[1])fail("请先设置有效的推单日期范围");
    return {factory,dates};
  }
  function guard(){
    checkStop();
    const current=info(); if(current.factory!==cmd.scope.factory || current.dates.some((d,i)=>d!==cmd.scope.dates[i]))fail("工厂或推单日期已变化，本轮已停止");
    if(Date.now()>cmd.expires)fail("指令已过期");
  }
  const click=e=>{guard();if(!e||e.disabled)fail("控件不可用");e.click()};
  const selected=()=>Number(document.body.innerText.match(/已选\s*(\d+)\s*条/)?.[1]??-1);
  const total=()=>Number(document.body.innerText.match(/全部结果\s*[(（]\s*(\d+)\s*条/)?.[1]??-1);
  const busy=()=>all(".el-loading-mask,.el-button.is-loading").length;
  // 上一批审核成功后列表会异步刷新，期间已选计数可能是旧值或暂时读不到（-1）。
  // 先等页面加载完再复读一次，避免把刷新窗口误当成人工勾选而中止整轮。
  async function ensureNoSelection(message){
    if(selected()===0)return;
    await wait(()=>!busy(),"页面仍在加载",12000);
    const end=Date.now()+4000;
    while(selected()!==0&&Date.now()<end)await sleep(150);
    const left=selected();
    if(left===0)return;
    fail(left<0?"无法读取已选条数，请确认订单审核列表已加载":message);
  }
  async function search(verify=guard){
    for(let attempt=0;attempt<2;attempt++){
      verify();
      await wait(()=>!busy(),"搜索结果未加载",12000);
      const button=one(all("button").filter(b=>text(b)==="搜索"),"无法定位搜索按钮");
      let loading=false, changed=false, responded=false;
      const start=performance.now(), before=total();
      const observer=new PerformanceObserver(list=>{
        if(list.getEntries().some(x=>x.startTime>=start && ["fetch","xmlhttprequest"].includes(x.initiatorType)))responded=true;
      });
      const render=new MutationObserver(records=>{
        if(busy())loading=true;
        if(records.some(r=>r.target.parentElement?.closest(".order-review-table-wrap") ||
            r.target.matches?.(".order-review-table-wrap")))changed=true;
      });
      observer.observe({entryTypes:["resource"]});
      render.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:["class"]});
      try{
        verify();
        if(button.disabled)fail("搜索按钮不可用");
        button.click();
        await wait(()=>loading||busy()||(responded&&(changed||before!==total())),"搜索未响应");
        break;
      }catch(e){
        if(e.message!=="搜索未响应"||attempt)throw e;
        await sleep(500);
      }finally{observer.disconnect();render.disconnect()}
    }
    await sleep(850);
    await wait(()=>!busy()&&total()>=0,"搜索结果未加载",12000);
    verify();
  }
  const material=()=>one(all(".el-cascader").filter(e=>e.querySelector('input[placeholder="材质/工艺"]')||e.dataset.fgMaterial),"找不到材质筛选框");
  function color(){
    const adjacent=material().parentElement.nextElementSibling;
    const candidates=all(".el-select").filter(e=>e.dataset.fgColor||text(e)==="颜色"||e.querySelector('input[placeholder="颜色"]')||all(".el-select__placeholder",e).some(x=>text(x)==="颜色"));
    if(candidates.length===1)return candidates[0];
    if(adjacent?.matches(".el-select.multiple") && all(".el-tag",adjacent).length && all(".el-tag",adjacent).every(t=>["标准","定制"].includes(text(t))))return adjacent;
    fail("颜色筛选框未确认，请手动清空颜色并展开筛选区");
  }
  async function clear(box){
    for(let i=0;i<60;i++){
      const tags=all(".el-tag",box);
      if(!tags.length)return;
      const close=all(".el-tag__close",box)[0];
      if(!close)fail("无法清空旧筛选，请先手动清空材质和颜色");
      click(close);await sleep(130);
    }
    fail("筛选项过多");
  }
  async function resetMaterial(){
    const box=material();
    box.dispatchEvent(new MouseEvent("mouseenter"));
    await sleep(150);
    const reset=all(".el-cascader__clear-icon,.el-input__clear",box)[0];
    if(reset){click(reset);await sleep(250)}
    await clear(material());
    const input=material().querySelector(".el-cascader__search-input");
    if(input?.value){
      input.value="";
      input.dispatchEvent(new Event("input",{bubbles:true}));
      input.blur();
    }
    await sleep(300);
    if(all(".el-tag",material()).length||material().querySelector(".el-cascader__search-input")?.value)
      fail("材质筛选未清空");
  }
  async function choose(box,values,isMat){
    const open=()=>all(isMat?".el-cascader-menu:first-child .el-cascader-node":".el-select-dropdown__item");
    const toggle=()=>click(box.querySelector(isMat?".el-cascader__search-input":".el-select__wrapper")||box);
    if(!open().length)toggle();
    const ready=()=>open().length;
    await sleep(500);
    if(!ready())toggle();
    await wait(ready,(isMat?"材质":"颜色")+"列表未展开，请检查页面遮挡");
    await sleep(350);
    const key=e=>text(e).replace(/\s*[(（]\d+[）)]\s*$/,"").replace(/\n\s*\d+$/,"").trim();
    const names=()=>open().map(key).filter(k=>k&&k!=="全选");
    const before=names();
    if(!before.length)fail("候选项尚未加载");
    if(values.some(name=>!before.includes(name)))await sleep(450);
    const options=names();
    if(!options.length)fail("候选项加载失败");
    const matched=values.filter(name=>options.includes(name));
    for(const name of matched){
      if(!open().length)toggle();
      const opt=await wait(()=>open().find(e=>key(e)===name),"找不到筛选项「"+name+"」");
      click(isMat?opt.querySelector(".el-checkbox")||opt:opt);
      await sleep(220);
    }
    const input=box.querySelector("input");
    input?.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",code:"Escape",bubbles:true}));
    input?.blur();
    document.body.dispatchEvent(new MouseEvent("mousedown",{bubbles:true}));
    document.body.dispatchEvent(new MouseEvent("mouseup",{bubbles:true}));
    await sleep(320);
    if(open().length){
      document.body.dispatchEvent(new MouseEvent("mousedown",{bubbles:true}));
      document.body.dispatchEvent(new MouseEvent("mouseup",{bubbles:true}));
      await sleep(400);
    }
    return {matched,options};
  }
  const list=()=>one(all(".order-review-table-wrap .vue-recycle-scroller"),"订单列表未就绪");
  const heads=e=>all(".virtual-table-row-th .virtual-table-row-td",e).map(text);
  const columns=["序号","推送时间","订单号","条码","材质","颜色","型号","图号","商品编码","单多","总件数","审核状态","挂起状态","商品类型","生产数量","实际生产张数","承诺发货时间","最晚发货时间","发货截止时间","发货状态"];
  function currentBarcode(el){
    const index=heads(list()).indexOf("条码");
    return el.isConnected ? text(el.children[index]).replace(/\s/g,"") : "";
  }
  function visibleRows(){
    const root=list(),h=heads(root);
    for(const k of ["序号","推送时间","订单号","条码","材质","颜色","审核状态","挂起状态"])if(!h.includes(k))fail("缺少列："+k);
    return all(".virtual-table-row-tr",root).filter(r=>r.getBoundingClientRect().bottom>0).map(el=>{
      const d={};
      h.forEach((k,i)=>{
        if(!columns.includes(k))return;
        const value=text(el.children[i]);
        d[k]=k==="图号"?value.replace(/[\r\n]/g,""):value.replace(/\s/g,"");
      });
      if(["多件成品","成品多件"].includes(d.挂起状态) && ["多","多件"].includes(d.单多)){
        if(d.商品类型==="成品")d.挂起状态="成品";
        if(d.商品类型==="半成品" && d.单多==="多件")d.挂起状态="多件";
      }
      // 「成品单件」是成品与单件的组合标签，同一行重绘时可能只显示「单件」。
      // 按商品类型归一：成品行仍记成品（不混入生产），其余按该行单多记单件。
      if(["单件成品","成品单件"].includes(d.挂起状态) && ["单","单件"].includes(d.单多)){
        d.挂起状态=d.商品类型==="成品"?"成品":"单件";
      }
      // 与 order_rows.parse 一致：虚拟行重绘时，组合标签可能变回该行的单多类型。
      // 必须在快照比较前处理，查询、勾选和提交复核共用此入口。
      if(d.商品类型==="半成品" && ["镜面皮革","镜面皮革卷材","pu防水"].includes(d.材质)
          && ["单件","多件"].includes(d.单多) && ["多件单件","单件多件"].includes(d.挂起状态)){
        d.挂起状态=d.单多;
      }
      return {el,d};
    });
  }
  async function expandPage(){
    const size=all(".el-pagination__sizes .el-select")[0];
    const n=total();
    if(!size || !n)return;
    const capacity=e=>Number((text(e)||e.querySelector("input")?.value||"").match(/\d+/)?.[0]);
    if(!capacity(size)||capacity(size)>=n)return;
    click(size.querySelector(".el-select__wrapper")||size);
    await wait(()=>all(".el-select-dropdown__item").length,"无法读取每页条数");
    const opts=all(".el-select-dropdown__item").filter(e=>/条.*页/.test(text(e))&&capacity(e)>=n);
    if(!opts.length){
      click(size.querySelector(".el-select__wrapper")||size);
      fail("共 "+n+" 条，超过可选每页条数，未使用不完整列表");
    }
    click(opts.sort((a,b)=>capacity(a)-capacity(b))[0]);
    await sleep(800);
    await wait(()=>capacity(size)>=n&&!busy(),"每页条数切换未生效");
    guard();
  }
  async function read(){
    await expandPage();
    try{return await snapshot()}catch(e){
      if(!/查询结果已变化|订单列表发生变化|订单字段不完整/.test(e.message))throw e;
      await sleep(800);
      return await snapshot();
    }
  }
  async function snapshot(visit, redrawn=false){
    guard();
    const n=total();
    if(n===0)return [];
    if(n<0)fail("结果总数不可读");
    const root=list(),map=new Map(),incomplete=new Map();
    root.scrollTop=0;
    try{
      const collect=async()=>{
        if(total()!==n)fail("查询结果已变化：总条数 "+n+" → "+total());
        for(const {d,el} of visibleRows()){
          const k=Number(d.序号);
          if(!Number.isInteger(k)||k<1||k>n)continue;
          const required=["条码","订单号"];
          if(cmd.rule)required.push("审核状态","挂起状态");
          if(cmd.rule?.materials)required.push("材质");
          if(cmd.rule?.colors)required.push("颜色");
          const absent=required.filter(field=>!d[field]);
          if(absent.length){incomplete.set(k,absent.join("、"));continue}
          const previous=map.get(k);
          if(previous){
            const changes=columns.filter(key=>previous[key]!==d[key]);
            if(changes.length){
              // 滚动时虚拟行会被复用。只接受重新读取后完全恢复的行。
              await sleep(250);
              guard();
              const rows=visibleRows().filter(row=>Number(row.d.序号)===k);
              if(total()===n && rows.length===1 && columns.every(key=>previous[key]===rows[0].d[key])){
                if(visit)await visit(rows[0].d,rows[0].el);
                continue;
              }
              const diff=changes.map(key=>key+"「"+previous[key]+"」→「"+d[key]+"」");
              fail("订单列表发生变化：序号 "+k+"，条码 "+previous.条码+"，"+diff.join("，"));
            }
          }
          if(visit)await visit(d,el);
          map.set(k,d);
        }
      };
      for(let pass=0;pass<2&&map.size<n;pass++){
        const direction=pass===0?1:-1;
        root.scrollTop=pass===0?0:root.scrollHeight;
        for(let i=0;i<180;i++){
          guard();
          await sleep(i===0?350:125);
          await collect();
          if(map.size===n)break;
          const y=root.scrollTop;
          root.scrollTop+=direction*Math.max(40,root.clientHeight*(pass===0 ? .52 : .31));
          if(root.scrollTop===y){await sleep(350);await collect();break}
        }
      }
      const missing=()=>Array.from({length:n},(_,i)=>i+1).filter(k=>!map.has(k));
      if(map.size<n){
        for(const k of missing()){
          if(Date.now()>cmd.expires-1200)break;
          if(map.has(k))continue;
          root.scrollTop=Math.max(0,(k-.5)*root.scrollHeight/n-root.clientHeight/2);
          root.dispatchEvent(new Event("scroll"));
          guard();
          await sleep(400);await collect();
        }
      }
      // 虚拟列表可能在滚动结束后才挂载缺行，回到缺口两侧再采集。
      if(map.size<n && !visit){
        for(const offset of [-0.25,0.25]){
          for(const k of missing().slice(0,8)){
            if(Date.now()>cmd.expires-1500 || map.has(k))break;
            root.scrollTop=Math.max(0,(k-.5)*root.scrollHeight/n-root.clientHeight*(.5+offset));
            root.dispatchEvent(new Event("scroll"));
            await sleep(250);guard();await collect();
          }
          if(map.size===n)break;
        }
      }
      if(map.size!==n){
        // 仅查询时通知虚拟列表重新布局。丢弃旧快照，避免拼接两次读取的订单。
        if(!visit && !redrawn && (!cmd.expires || Date.now()<cmd.expires-5000)){
          guard();
          root.scrollTop=0;
          window.dispatchEvent(new Event("resize"));
          await sleep(450);
          guard();
          if(total()!==n)fail("查询结果已变化：总条数 "+n+" → "+total());
          return await snapshot(null,true);
        }
        const gaps=missing().slice(0,8).map(k=>k+(incomplete.has(k)?"（缺"+incomplete.get(k)+"）":"（网页未显示有效行）"));
        fail("共 "+n+" 条，缺少序号 "+gaps.join("、")+"，已补读仍不完整，未参与建批");
      }
      if(new Set([...map.values()].map(d=>d.条码)).size!==n)fail("订单列表发生变化，条码重复");
    }finally{root.scrollTop=0}
    guard();
    return Array.from(map.values()).sort((a,b)=>Number(a.序号)-Number(b.序号));
  }
  async function uncheck(codes){
    const expected=new Set(codes),root=list();
    for(let pass=0;pass<2;pass++){
      root.scrollTop=pass===0 ? 0 : root.scrollHeight;
      for(let i=0;i<80;i++){
        guard();
        await sleep(i===0 ? 300 : 120);
        for(const {d,el} of visibleRows()){
          if(!expected.has(d.条码)||currentBarcode(el)!==d.条码)continue;
          const box=el.querySelector("input[type=checkbox]");
          if(!box)fail("无法核对勾选状态");
          if(!box.checked)continue;
          if(box.disabled)fail("条码 "+d.条码+" 的勾选框不可用");
          click(box);
          await sleep(60);
        }
        if(selected()===0)return {released:true};
        const y=root.scrollTop;
        root.scrollTop+=(pass===0?1:-1)*Math.max(40,root.clientHeight*(pass===0 ? 0.52 : 0.31));
        if(root.scrollTop===y){await sleep(300);if(selected()===0)return {released:true};break}
      }
    }
    fail("仍有勾选，请手动取消后再继续");
  }
  async function shops(){
    await ensureNoSelection("请先取消页面上的订单勾选");
    const box=one(all(".el-cascader").filter(e=>e.querySelector('input[placeholder="选择店铺"]') ||
      e.dataset.fgShop),"请展开筛选区，确认「选择店铺」可见");
    box.dataset.fgShop="1";
    const tags=()=>all(".el-tag",box);
    const input=box.querySelector(".el-cascader__search-input")||box.querySelector("input");
    if(tags().length||input?.value)fail("请先清空方果的店铺筛选，再核对独立批");
    const menus=()=>all(".el-cascader-menu");
    const nodes=i=>all(".el-cascader-node",menus()[i]||document.createElement("div"));
    const name=e=>text(e.querySelector(".el-cascader-node__label")||e);
    const close=()=>{
      input?.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",code:"Escape",bubbles:true}));
      input?.blur();
      document.body.dispatchEvent(new MouseEvent("mousedown",{bubbles:true}));
      document.body.dispatchEvent(new MouseEvent("mouseup",{bubbles:true}));
    };
    const listing=cmd.op==="shops", paths=[], wanted=new Set(cmd.shops);
    let changed=false, searched=false;
    try{
      if(menus().length)fail("请先关闭其他下拉菜单");
      click(input||box);
      await wait(()=>nodes(0).length,"店铺列表未展开");
      const platforms=nodes(0).map(name);
      for(const platform of platforms){
        if(!listing && ![...wanted].some(p=>p.startsWith(platform+"/")))continue;
        const parent=one(nodes(0).filter(e=>name(e)===platform),"店铺平台不明确");
        parent.dispatchEvent(new MouseEvent("mouseenter"));
        click(parent.querySelector(".el-cascader-node__label")||parent);
        await wait(()=>nodes(1).length && (parent.classList.contains("in-active-path") ||
          parent.getAttribute("aria-expanded")==="true" || parent.classList.contains("is-active")),
          "未确认店铺平台 "+platform);
        await sleep(350);
        // 虚拟菜单会复用行。每次切换平台都从顶部开始，并在滚动后重新读取。
        const menu=menus()[1];
        const scroll=[menu,...all("*",menu)].find(e=>e.clientHeight &&
          e.scrollHeight>e.clientHeight+1 && /auto|scroll/.test(getComputedStyle(e).overflowY));
        if(scroll && scroll.scrollTop){scroll.scrollTop=0;await sleep(150)}
        for(;;){
          guard();
          if(menus()[1]!==menu || !nodes(1).length)fail("店铺菜单已变化，请重新同步 "+platform);
          for(const child of nodes(1)){
            const path=platform+"/"+name(child);
            paths.push(path);
            if(listing||!wanted.has(path))continue;
            const check=child.querySelector(".el-checkbox");
            if(!check||check.classList.contains("is-disabled"))fail("无法选择店铺 "+path);
            changed=true;
            click(check);
            await wait(()=>check.checked||check.classList.contains("is-checked")||check.querySelector("input")?.checked,
                       "店铺未选中 "+path);
            wanted.delete(path);
          }
          if(!scroll || (!listing && ![...wanted].some(p=>p.startsWith(platform+"/"))))break;
          const top=scroll.scrollTop;
          if(top+scroll.clientHeight>=scroll.scrollHeight-1)break;
          scroll.scrollTop+=Math.max(1,Math.floor(scroll.clientHeight*0.8));
          await sleep(150);
          if(scroll.scrollTop<=top)fail("店铺列表未滚动，请重新同步 "+platform);
        }
      }
      if(listing)return {shops:[...new Set(paths)]};
      if(wanted.size)fail("网页未找到店铺 "+[...wanted].join("、")+"，请在建批规则 → 独立批规则中同步并核对店名");
      await wait(()=>changed&&tags().length,"店铺已点击但未确认选中，请检查店铺筛选");
      close();
      searched=true;
      await search();
      const filtered=await read();
      const original=new Map(cmd.baseline.map(d=>[d.条码,d.订单号]));
      if(filtered.some(d=>original.get(d.条码)!==d.订单号))fail("订单列表发生变化：店铺结果与原订单不符");
      return {codes:filtered.map(d=>d.条码)};
    }finally{
      restoring=true;
      close();
      if(changed){
        await sleep(200);
        await clear(box);
        if(tags().length)fail("店铺筛选未清空，请人工核对");
      }
      if(searched){
        await search();
        const restored=await read();
        const byCode=new Map(restored.map(d=>[d.条码,d]));
        if(restored.length!==cmd.baseline.length||cmd.baseline.some(d=>{
          const current=byCode.get(d.条码);
          return !current||columns.some(k=>k!=="序号"&&current[k]!==d[k]);
        }))fail("订单列表发生变化：恢复店铺筛选后明细不一致");
      }
    }
  }
  async function query(){
    await ensureNoSelection("请先取消页面上的订单勾选");
    const morningProduction=cmd.rule.morning && ["单件","多件"].includes(cmd.rule.reason);
    const mat=material(),col=morningProduction || cmd.op==="options" ? color() : null;
    mat.dataset.fgMaterial="1";
    // 只撤销程序上次添加的早班颜色筛选，保留人工选择。
    const previous=document.querySelector('[data-fg-auto-standard="1"]');
    if(previous){
      const tags=all(".el-tag",previous);
      const expected=(previous.dataset.fgAutoColors || "标准").split(",");
      if(!col && tags.length && tags.every(t=>expected.includes(text(t))))await clear(previous);
      delete previous.dataset.fgAutoColors;
      delete previous.dataset.fgAutoStandard;
    }
    if(col){
      col.dataset.fgColor="1";
      await clear(col);
    }
    await resetMaterial();
    if(cmd.rule.node || cmd.rule.morning){
      const selectors=all(".el-select");
      const single=selectors.find(e=>e.dataset.fgKind||text(e)==="单/多件"||e.querySelector('input[placeholder="单/多件"]'))
        ||selectors.find(e=>["单件","多件"].includes(text(e)));
      if(single){
        single.dataset.fgKind="1";
        await clear(single);
        if(text(single) && text(single)!=="单/多件"){
          for(const el of [single,single.querySelector(".el-select__wrapper")].filter(Boolean)){
            el.dispatchEvent(new MouseEvent("mouseenter"));
            el.dispatchEvent(new MouseEvent("mouseover",{bubbles:true}));
          }
          await sleep(180);
          const reset=single.querySelector(".el-select__clear,.el-icon-circle-close");
          if(!reset)fail("请先清空单/多件下拉筛选");
          click(reset);await sleep(200);
          if(["单件","多件"].includes(text(single)))fail("单/多件下拉筛选未清空");
        }
      }
    }
    const pending=all("button,label,.el-radio-button__inner,.el-radio__label,span").find(e=>text(e)==="未审核"&&!e.closest(".virtual-table-row-tr"));
    if(!pending)fail("请先切换至未审核");
    click(pending);
    await sleep(300);
    const found=new Set();
    const mixed=cmd.rule.reason==="单件和多件";
    const types=mixed?["单件","多件"]:[cmd.rule.reason];
    const active=new Set();
    for(const el of all("label")){
      const name=text(el).match(/^(正常单|单件|多件|成品|退货|补差价|作废\/锁单)\s*[(（]/)?.[1];
      if(!name)continue;
      found.add(name);
      const finishedOnly=cmd.rule.node || (cmd.rule.reason==="成品" && cmd.rule.morning);
      const empty=mixed && /[(（]\s*0\s*[)）]/.test(text(el));
      const wanted=(!finishedOnly && name==="正常单")||(types.includes(name)&&!empty);
      if(wanted)active.add(name);
      if(el.querySelector("input")?.checked!==wanted){click(el);await sleep(130)}
      if(el.querySelector("input")?.checked!==wanted)fail("挂起原因未生效");
    }
    if(!found.has("正常单")||!types.some(t=>found.has(t)))fail("挂起原因不可用");
    if(mixed&&!active.size)return {rows:[],note:"单件、多件均无订单"};
    if(cmd.rule.finished_kind){
      const box=one(all(".el-select").filter(e=>e.dataset.fgKind||text(e)==="单/多件"),"找不到单/多件下拉框");
      click(box.querySelector(".el-select__wrapper")||box);
      click(await wait(()=>all(".el-select-dropdown__item").find(e=>text(e)===cmd.rule.finished_kind),"单多选项未找到"));
      await wait(()=>text(box)===cmd.rule.finished_kind,"单多筛选未生效");
    }
    await search();
    if(cmd.op==="options"){
      const result={materials:[],colors:[]};
      if(total()===0){
        await sleep(500);
        if(total()===0)return result;
      }
      const picked=await choose(material(),cmd.rule.materials.split(",").filter(Boolean),true);
      result.materials=[...new Set(picked.options)];
      if(picked.matched.length){
        await search();
        if(total()>0)result.colors=[...new Set((await choose(col,[],false)).options)];
      }
      guard();
      return result;
    }
    const catalog={materials:[],colors:[]};
    for(const [field,box,values] of [["材质",mat,cmd.rule.materials],["颜色",col,cmd.rule.colors]]){
      if(!box)continue;
      if(!values && (cmd.rule.node || cmd.rule.morning))continue;
      if(total()===0){
        await sleep(400);
        if(total()===0)return {rows:[],note:"搜索结果为零"};
      }
      if(field==="颜色" && morningProduction){
        box.dataset.fgAutoStandard="1";
        box.dataset.fgAutoColors=values;
      }
      const isMat=field==="材质", targets=values.split(",").filter(Boolean);
      let {matched,options}=await choose(isMat?material():box,targets,isMat);
      if(isMat && targets.length && !matched.length){
        await resetMaterial();
        await search();
        if(total()===0)return {catalog,rows:[],note:"材质无匹配项，重查结果为空"};
        ({matched,options}=await choose(material(),targets,true));
      }
      catalog[field==="材质"?"materials":"colors"]=options;
      if(!matched.length){
        // 混合查询重查后仍无目标材质，当前列表包含无关材质，不能用它核对订单。
        if(mixed && isMat && targets.length)
          return {catalog,rows:[],note:"材质无匹配项，可选："+options.join("、")};
        const rows=await read();
        if(rows.some(r=>targets.includes(r[field])))fail(field+"选项与订单明细不一致，请重新查询");
        return {catalog,rows:[],note:field+"无匹配项，可选："+options.join("、")};
      }
      await search();
    }
    return {catalog,rows:await read()};
  }
  const layoutLabel=()=>one(all("label").filter(e=>/^排版方案/.test(text(e))),"排版方案不明确");
  const layoutName=e=>text(e).replace(/\s/g,"").replace(/^排版方案[:：]?/,"").replace(/^UV[:：]/i,"");
  const layoutControl=".el-dropdown,.el-select,.el-select__wrapper,.el-dropdown-link,[aria-haspopup=menu],[role=combobox]";
  const layoutValue=e=>["生产","货架成品"].includes(layoutName(e));
  function layoutArea(label){
    if(label.querySelector(layoutControl)||layoutValue(label))return label;
    // 同行还有审核按钮和菲林方案，只认排版标签紧邻的方案控件。
    const next=label.nextElementSibling;
    if(!next||next.matches("label")||/菲林|审核|批次/.test(text(next)))return label;
    return next.matches(layoutControl)||next.querySelector(layoutControl)||layoutValue(next)?next:label;
  }
  // 排版方案是站点自绘的 CSS Module 下拉（div.drop-down___hash 内为 p 行），也要算作菜单容器。
  const layoutMenu=".el-popper,.el-dropdown-menu,.el-select-dropdown,[role=menu],[role=listbox],.el-popover,[role=option],[role=menuitem],.el-dropdown-menu__item,.el-select-dropdown__item,[class*=drop-down]";
  function currentLayout(label){
    const area=layoutArea(label);
    // Only the displayed value counts. The menu may be mounted inside the trigger.
    const parts=[];
    const walker=document.createTreeWalker(area,NodeFilter.SHOW_TEXT);
    for(let node; (node=walker.nextNode()); ){
      const el=node.parentElement;
      if(el.closest(layoutMenu+",i,svg,script,style,[aria-hidden=true]") ||
         !el.getClientRects().length || getComputedStyle(el).visibility==="hidden")continue;
      parts.push(node.nodeValue);
    }
    const name=parts.join("").replace(/\s/g,"").replace(/^排版方案[:：]?/,"").replace(/^UV[:：]/i,"");
    const values=new Set(all("input:not([type=checkbox]):not([type=hidden])",area)
      .filter(e=>!e.closest(layoutMenu)).map(e=>e.value.trim()).filter(Boolean));
    if(name)values.add(name);
    return values.size===1?[...values][0]:"";
  }
  const layoutMatches=label=>currentLayout(label)===cmd.layout;
  async function chooseLayout(){
    const label=layoutLabel();
    if(!label.querySelector("input")?.checked){
      click(label);
      await wait(()=>layoutLabel().querySelector("input")?.checked,"排版方案未启用");
      await sleep(250);
    }
    if(layoutMatches(layoutLabel()))return;
    const current=layoutLabel(),area=layoutArea(current);
    const selector=".el-select__wrapper,.el-dropdown-link,[aria-haspopup=menu],.el-tooltip__trigger,.el-dropdown,.el-select input,.el-icon-arrow-down,.el-icon,.el-select__caret";
    const sibling=current.nextElementSibling;
    const adjacent=sibling?.matches(".el-icon-arrow-down,.el-select__caret,.el-dropdown,.el-dropdown-link,[aria-haspopup=menu]") &&
      !/菲林|审核|批次/.test(text(sibling)) ? [sibling] : [];
    const triggers=[...new Set([...adjacent,...(area!==current?[area]:[]),...all(selector,area),
      ...all("span,div,a",area).filter(layoutValue)])]
      .filter(e=>{
        const button=e.closest("button");
        return (!button||(!button.disabled&&layoutValue(button))) &&
          !e.closest("label")?.innerText.includes("菲林");
      });
    if(!triggers.length)fail("找不到排版方案下拉按钮，目标："+cmd.layout);
    const menu=layoutMenu;
    const options=()=>all(".el-dropdown-menu__item,.el-select-dropdown__item,[role=menuitem],[role=option],li,"+
      menu.split(",").map(q=>q+" :is(span,div,a,p)").join(","))
      .filter(e=>!e.closest("button,.virtual-table-row-tr,.el-icon-edit,[role=button][aria-label=编辑]") && layoutName(e)===cmd.layout);
    const mouse=(el,type)=>{
      guard();
      const box=el.getBoundingClientRect();
      const EventType=type.startsWith("pointer")?PointerEvent:MouseEvent;
      el.dispatchEvent(new EventType(type,{view:window,bubbles:!type.endsWith("enter"),
        cancelable:true,clientX:box.x+box.width/2,clientY:box.y+box.height/2,
        pointerType:"mouse",buttons:type.endsWith("down")?1:0}));
    };
    for(const trigger of triggers.slice(0,8)){
      if(!trigger.isConnected)continue;
      for(const type of ["pointerover","pointerenter","mouseover","mouseenter","mousemove"])mouse(trigger,type);
      await sleep(420);
      if(!options().length && trigger.getAttribute("aria-expanded")!=="true"){
        for(const type of ["pointerdown","mousedown","pointerup","mouseup"])mouse(trigger,type);
        await sleep(250);
        if(!options().length && trigger.isConnected && trigger.getAttribute("aria-expanded")!=="true"){
          // 方案文字可能嵌在复选框的 label 内，阻止点击文字连带取消排版。
          const preventToggle=e=>e.preventDefault();
          if(current.contains(trigger))trigger.addEventListener("click",preventToggle,{once:true});
          try{click(trigger)}finally{trigger.removeEventListener("click",preventToggle)}
        }
        await sleep(650);
      }
      const visible=options();
      const targets=visible.filter(e=>!visible.some(x=>x!==e&&e.contains(x)));
      if(targets.length>1)fail("排版方案候选重复："+cmd.layout);
      if(targets.length){
        const target=targets[0];
        const preventToggle=e=>e.preventDefault();
        if(current.contains(target))target.addEventListener("click",preventToggle,{once:true});
        try{click(target)}finally{target.removeEventListener("click",preventToggle)}
        await wait(()=>layoutMatches(layoutLabel()),"排版方案未切换到"+cmd.layout);
        await sleep(350);
        if(!layoutMatches(layoutLabel()))fail("排版方案切换后回退，目标："+cmd.layout+"，当前："+currentLayout(layoutLabel()));
        await wait(()=>layoutLabel().querySelector("input")?.checked,"排版方案已取消勾选");
        return;
      }
    }
    const names=all(menu).map(e=>text(e).slice(0,80)).join("、");
    const controls=triggers.map(e=>e.tagName+"."+String(e.className).slice(0,55)).join("、");
    fail("无法选择排版方案："+cmd.layout+"，可见菜单："+(names||"未展开")+"，控件："+controls);
  }
  const picked=new Set();
  async function verifySelection(pick=false){
    guard();
    const expected=new Set(cmd.codes), checked=new Set();
    if(!expected.size||expected.size!==cmd.codes.length)fail("计划条码异常");
    await snapshot(async(d,el)=>{
      const box=el.querySelector('input[type=checkbox]');
      if(!box)fail("无法核对勾选状态");
      if(pick && expected.has(d.条码) && !checked.has(d.条码)){
        if(box.checked)fail("已有勾选，请核实");
        if(box.disabled)fail("条码 "+d.条码+" 的勾选框不可用");
        if(currentBarcode(el)!==d.条码)fail("订单列表发生变化：序号 "+d.序号+"，条码 "+d.条码+" 所在行已刷新");
        picked.add(d.条码);
        click(box);
        await sleep(55);
      }
      if(box.checked!==expected.has(d.条码))fail("已选条码不一致");
      if(box.checked)checked.add(d.条码);
    });
    guard();
    if(selected()!==expected.size||checked.size!==expected.size)fail("已选条码不一致");
    const layout=one(all("label").filter(e=>/^排版方案/.test(text(e))),"排版方案不明确");
    if(!layout.querySelector("input")?.checked||!layoutMatches(layout))fail("排版方案不一致");
  }
  function reviewAction(){
    const title="审核并生成批次";
    const candidates=all("button").filter(b=>text(b)===title || /^审核并生成批次\s*\|$/.test(text(b)));
    if(!candidates.length)fail("未找到审核并生成批次按钮");
    const button=one(candidates,"找到多个审核并生成批次按钮");
    if(button.matches(":disabled,[aria-disabled=true],.is-disabled"))fail("审核按钮不可用");
    if(text(button)===title)return button;
    // 分体按钮的右侧是菜单，事件绑定在左侧文字区。
    return one(all(":scope > span > div:first-child",button).filter(e=>text(e)===title),
               "无法唯一定位审核按钮左侧文字区");
  }
  // A status read needs no timers or second WebEngine round trip.
  if(cmd.op==="status"){
    try{
      if(location.pathname!=="/factory/usual/orderReview")return {factory:sessionFactory(),reviewReady:false};
      return info();
    }catch(e){return {error:e.message}}
  }
  return run().catch(e=>({error:e.message}));
  async function batchList(){
    const changed=error=>({error,batchChanged:true});
    const factory=()=>document.body.innerText.slice(0,300).match(/[（(]\s*(\d+)\s*[）)]/)?.[1];
    if(cmd.auto){
      const sameFactory=()=>{
        if(location.origin!=="https://fangguo.com"||!location.pathname.startsWith("/factory/")||
           factory()!==cmd.factory||Date.now()>cmd.expires)fail("批次查询工厂不一致或已超时");
      };
      const exact=(selector,label)=>all(selector).filter(e=>text(e)===label);
      await wait(()=>factory()&&document.body.innerText.includes("批次管理"),"批次查询页未登录或菜单未加载",18000);
      sameFactory();
      if(!document.body.innerText.includes("按批次展示")){
        const menu=exact("a,li,button,span,div","批次管理").find(e=>!e.querySelector("a,li,button,span,div"));
        if(!menu)fail("找不到批次管理菜单");
        menu.click();
      }
      await wait(()=>document.body.innerText.includes("按批次展示")&&
        document.body.innerText.includes("按日期展示")&&!busy(),"批次管理未加载",15000);
      sameFactory();
      const tab=exact('[role="tab"],.el-tabs__item,button,span,div',"按批次展示")[0];
      if(tab)tab.click();
      await wait(()=>all(".el-date-editor input").length===2&&!busy(),"无法定位合批日期");
      const allPrint=exact(".el-radio-button,button,[role=radio],.el-radio-button__inner","全部")[0];
      if(!allPrint)fail("未找到批次管理的全部打印状态");
      allPrint.click();
      await sleep(300);
      await wait(()=>!busy(),"批次列表加载中");
      sameFactory();
      const expected=[cmd.day+" 00:00:00",cmd.day+" 23:59:59"];
      const current=()=>all(".el-date-editor input");
      const today=()=>current().length===2&&current().every((e,i)=>e.value.trim()===expected[i]);
      if(!today()){
        current()[0].click();
        await sleep(350);
        const shortcut=exact(".el-picker-panel__shortcut, .el-picker-panel button","今天")[0];
        if(shortcut)shortcut.click();
        else{
          for(let i=0;i<2;i++){
            const el=current()[i];
            el.focus();
            el.value=expected[i];
            el.dispatchEvent(new Event("input",{bubbles:true}));
            el.dispatchEvent(new Event("change",{bubbles:true}));
            await sleep(120);
          }
          current()[1].dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",code:"Enter",bubbles:true}));
        }
        await sleep(300);
        const ok=exact(".el-picker-panel button","确定")[0];
        if(ok&&!ok.disabled)ok.click();
        document.body.dispatchEvent(new MouseEvent("mousedown",{bubbles:true}));
        document.body.dispatchEvent(new MouseEvent("mouseup",{bubbles:true}));
        await wait(today,"无法设置今天全天的合批日期");
      }
      await search(()=>{
        sameFactory();
        if(!today())fail("合批日期发生变化");
      });
    }
    const id=factory(),path=location.href;
    const check=()=>{
      if(location.origin!=="https://fangguo.com" || !location.pathname.startsWith("/factory/") ||
         location.href!==path || !id || factory()!==id || Date.now()>cmd.expires ||
         !document.body.innerText.includes("按批次展示"))fail("请打开方果 ERP → 批次管理 → 按批次展示，展开左侧菜单");
      const dates=all(".el-date-editor input").map(e=>e.value.trim()).filter(Boolean);
      if(dates.length!==2 || dates[0]!==cmd.day+" 00:00:00" || dates[1]!==cmd.day+" 23:59:59")
        fail("请将批次管理日期设为今天全天，清除其他筛选后搜索");
    };
    check();
    const n=total(),result=new Map();
    if(!all("button").some(b=>text(b)==="搜索")||!document.body.innerText.includes("按日期展示"))
      fail("请进入批次管理，按批次展示");
    const active=()=>Number(text(all(".el-pager .is-active,.el-pager .active")[0]));
    if(n<0||busy()||active()>1)fail("请在批次管理搜索完成后从第一页同步");
    const clean=e=>text(e).replace(/\s/g,"");
    const grid=()=>one(all(".vue-recycle-scroller,.el-table,.el-table-v2,table").filter(e=>
      !e.closest(".el-table") || e.matches(".el-table")).filter(e=>
      clean(e).includes("合批次时间")&&clean(e).includes("批次号")),"请显示合批次时间和批次号列");
    for(let page=1;result.size<n;page++){
      check();
      const root=grid(),scroll=root.matches(".vue-recycle-scroller")?root:root.querySelector(".vue-recycle-scroller,.el-table-v2__body .el-vl__window");
      const h=all(".virtual-table-row-th .virtual-table-row-td,thead th,.el-table-v2__header-cell",root).map(clean);
      const cols=["序号","合批次时间","批次号","套图","印刷"].map(k=>one(h.flatMap((v,i)=>v===k?[i]:[]),"请显示列："+k));
      const scheme=h.indexOf("审核方案"), category=h.indexOf("类别"), kind=h.indexOf("单多件");
      const labels=cell=>{
        if(!cell)return "";
        const tags=all(".el-tag",cell);
        const parts=tags.length?tags.map(clean):text(cell).split(/[、,，\n]+/).map(v=>v.trim());
        return [...new Set(parts.filter(Boolean))].join("、");
      };
      const before=result.size;
      if(scroll)scroll.scrollTop=0;
      for(let step=0;step<300;step++){
        await sleep(140);
        check();
        if(total()!==n||busy()||(active()&&active()!==page))return changed("批次列表发生变化，请重新搜索");
        for(const row of all(".virtual-table-row-tr,tbody tr,.el-table-v2__row",root)){
          const [seq,stamp,no,progress,printing]=cols.map(i=>clean(row.children[i]));
          if(!seq&&!stamp)continue;
          const count=progress.match(/^(\d+)\/(\d+)$/);
          if(!/^\d+$/.test(seq)||!stamp.startsWith(cmd.day)||!no||!count||Number(count[1])>Number(count[2]))
            fail("批次数据不完整或日期不符，请核对套图列和查询日期");
          const printed=printing.match(/^(\d+)\/(\d+)$/);
          if(!printed||Number(printed[2])!==Number(count[2])||Number(printed[1])>Number(printed[2]))
            fail("批次 "+no+" 印刷数量异常，请核对印刷列和套图总数");
          const item={no,time:stamp.slice(10),mapped:Number(count[1]),total:Number(count[2]),printed:Number(printed[1]),
            scheme:clean(row.children[scheme]),category:labels(row.children[category]),
            kind:labels(row.children[kind])};
          const previous=result.get(no);
          if(previous){
            const fields={mapped:"套图",printed:"印刷",total:"总数",time:"合批时间",scheme:"审核方案",category:"类别",kind:"单多件"};
            const diff=Object.keys(fields).filter(k=>previous[k]!==item[k])
              .map(k=>fields[k]+" "+previous[k]+"→"+item[k]);
            if(diff.length)return changed("批次内容变化 · "+no+" · "+diff.join("，"));
          }
          result.set(no,item);
        }
        if(!scroll||scroll.scrollTop+scroll.clientHeight>=scroll.scrollHeight-1)break;
        scroll.scrollTop+=Math.max(1,Math.floor(scroll.clientHeight*.7));
      }
      if(result.size===n)break;
      const next=one(all(".el-pagination button.btn-next"),"未读全批次，请重查");
      check();
      if(before===result.size||next.disabled||active()!==page)fail("未读全批次，请从第一页重查");
      next.click();
      await wait(()=>active()===page+1&&!busy()&&all(".virtual-table-row-tr,tbody tr,.el-table-v2__row",grid())
        .some(r=>clean(r.children[cols[2]])&&!result.has(clean(r.children[cols[2]]))),"批次翻页未完成",12000);
    }
    check();
    if(result.size!==n||total()!==n||busy())return changed("批次数量变化，请重查");
    return {factory:id,rows:[...result.values()]};
  }
  async function run(){
    if(cmd.op==="batchList")return batchList();
    if(cmd.op==="reviewToday"){
      const before=info();
      if(busy())fail("审核页面加载中");
      const expected=[cmd.day+" 00:00:00",cmd.day+" 23:59:59"];
      const today=state=>state.dates.every((d,i)=>d===expected[i]);
      if(today(before))return {...before,dateChecked:true};
      if(selected()>0)return before;
      const editor=reviewEditor();
      if(editor.contains(document.activeElement)||all(".el-picker-panel").length)return before;
      if(Date.now()+4800>cmd.expires)fail("审核页面加载中");
      const start=all("input",editor)[0];
      // Qt 网页未获焦时面板可能保持隐藏。只使用推单日期框关联的快捷项。
      const panel=()=>document.getElementById(start.getAttribute("aria-controls")||"");
      const pick=()=>{
        const linked=panel();
        const buttons=linked ? Array.from(linked.querySelectorAll("button.el-picker-panel__shortcut"))
          : all(".el-picker-panel button");
        return buttons.find(e=>!e.disabled&&e.textContent.trim()==="今天");
      };
      const open=!pick();
      if(open){
        start.dispatchEvent(new MouseEvent("mousedown",{bubbles:true,cancelable:true,view:window,buttons:1}));
        start.focus();
        start.dispatchEvent(new MouseEvent("mouseup",{bubbles:true,cancelable:true,view:window}));
        if(!pick())start.click();
      }
      try{
        const shortcut=await wait(pick,"未找到推单日期的今天按钮",1800);
        const current=info();
        if(current.factory!==before.factory||current.dates.some((d,i)=>d!==before.dates[i])||
           selected()>0||Date.now()>=cmd.expires)fail("页面已变化，请核对推单日期");
        shortcut.click();
        await sleep(350);
        const ok=all("button",panel()||shortcut.closest(".el-picker-panel")||editor).find(e=>text(e)==="确定");
        if(ok&&!ok.disabled)ok.click();
        await wait(()=>today(info()),"未能自动选择今天全天，请手动核对推单日期",1500);
      }finally{
        if(open)start.blur();
        if(open&&all(".el-picker-panel").length){
          document.body.dispatchEvent(new MouseEvent("mousedown",{bubbles:true}));
          document.body.dispatchEvent(new MouseEvent("mouseup",{bubbles:true}));
        }
      }
      await sleep(300);
      const after=info();
      if(before.factory!==after.factory)fail("工厂已变化，请核对推单日期");
      if(!today(after))fail("推单日期已回退，请核对日期");
      return {...after,dateChecked:true};
    }
    guard();
    if(cmd.op==="shops"||cmd.op==="matchShops")return shops();
    if(cmd.op==="query"||cmd.op==="options"){
      const result=await query();
      guard();
      return result;
    }
    if(cmd.op==="prepare"){
      if(selected()!==0)fail("已有勾选，请核实");
      const before=currentLayout(layoutLabel());
      await chooseLayout();
      try{
        await verifySelection(true);
        const after=currentLayout(layoutLabel());
        if(after!==cmd.layout)fail("勾选后排版方案不一致，目标："+cmd.layout+"，当前："+after);
        return {ready:true,before,after};
      }catch(error){
        if(!picked.size)throw error;
        restoring=true;
        try{
          guard();
          await uncheck(picked);
        }catch(cleanup){
          fail(error.message+"；撤销失败："+cleanup.message+"，请人工核对勾选");
        }
        fail(error.message+"；已撤销本轮勾选");
      }
    }
    if(cmd.op==="release"){
      if(selected()===0)return {released:true};
      return await uncheck(cmd.codes||[]);
    }
    if(cmd.op==="submit"){
      let submit;
      try{
        await verifySelection();
        submit=reviewAction();
        if(cmd.submitUntil && Date.now()>=cmd.submitUntil)fail("已到提交截止时间");
      }catch(error){
        try{
          if(selected()!==0)await uncheck(cmd.codes);
        }catch(cleanup){
          return {notClicked:true,error:error.message+"；撤销失败，请人工核对："+cleanup.message};
        }
        return {notClicked:true,error:error.message+"；未点击审核，已撤销勾选"};
      }
      // 复查只生成一次性操作。主窗口收到结果后再次检查停止状态才允许执行。
      if(!cmd.commitKey)return {notClicked:true,reason:"未获得最终提交授权"};
      const validUntil=Date.now()+2000;
      globalThis[cmd.commitKey]=()=>{
        delete globalThis[cmd.commitKey];
        try{
          guard();
          if(Date.now()>=validUntil || (cmd.submitUntil && Date.now()>=cmd.submitUntil))fail("提交授权过期");
          const label=layoutLabel();
          if(selected()!==cmd.codes.length || busy() || !label.querySelector("input")?.checked ||
             !layoutMatches(label) || !submit.isConnected || submit.disabled ||
             reviewAction()!==submit)
            fail("页面状态变化，请重新核对");
        }catch(e){return {notClicked:true,reason:e.message}}
        submit.click();
        return {clicked:true};
      };
      setTimeout(()=>delete globalThis[cmd.commitKey],2200);
      return {awaitingCommit:true};
    }
    fail("未知操作");
  }
}

