// Only installed on the two auxiliary read-only pages, never the review page.
(() => {
  const paths = {
    "/factory/usual/orderList": "/fgapp/order/factory/trade/page",
    "/factory/usual/barcode": "/fgapp/order/factory/trade/details/page"
  };
  const path = location.pathname, endpoint = paths[path];
  if (location.origin !== "https://fangguo.com" || !endpoint) return;
  const orders = path.endsWith("/orderList");
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const visible = q => [...document.querySelectorAll(q)].filter(e => e.getClientRects().length);
  const one = a => a.length === 1 ? a[0] : null;
  const text = e => e?.innerText.trim();
  const input = name => one(visible("input,textarea").filter(e => e.placeholder.startsWith(name)));
  const button = () => one(visible("button").filter(e => text(e) === "搜索" && !e.disabled));
  const fail = message => { throw Error(message) };
  const pick = (obj, keys) => Object.fromEntries(keys.map(k => [k, obj[k]]));
  const project = row => orders ? {
    ...pick(row, ["tid","num","cancelStatus","lastLogisticsTime","dfStatus"]),
    tradeOrderItems: row.tradeOrderItems.map(x => pick(x,
      ["tid","barcode","num","batchNo","shipStatus","lockStatus","cancelStatus","refundStatus"]))
  } : pick(row, ["tid","barCode","batchNo"]);
  // Observe only the result of the page's own search. Never copy request headers or session data.
  let pending = null;
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function(body) {
    const request = pending;
    if (request) this.addEventListener("load", () => {
      if (pending !== request) return;
      try {
        const url = new URL(this.responseURL);
        if (url.origin !== location.origin || url.pathname !== endpoint) return;
        const data = this.responseType === "json" ? this.response : JSON.parse(this.responseText);
        const query = JSON.parse(body);
        if (this.status !== 200 || ![0,200].includes(data.code) || Number(query.pageNo) !== request.page)
          fail("查询页码或状态异常");
        request.rows = data.data.list.map(project);
        request.size = Number(query.pageSize);
      } catch { request.error = true }
    }, {once:true});
    return send.apply(this, arguments);
  };
  window.fgRead = async cmd => {
    const guard = () => {
      if (Date.now() >= cmd.expires) fail("工厂端查询超时");
      const id = document.body.innerText.slice(0,300).match(/[（(]\s*(\d+)\s*[）)]/)?.[1];
      if (location.pathname !== path || id !== cmd.scope.factory) fail("查询页工厂编号不一致");
    };
    const wait = async (fn,msg) => {
      for (let i=0; i<130; i++) {
        guard();
        const value = fn();
        if (value) return value;
        await sleep(100);
      }
      fail(msg);
    };
    const idle = () => !visible(".el-loading-mask,.el-button.is-loading").length;
    const fields = orders ? ["订单查询，"] : ["条码，","批次号"];
    try {
      guard();
      if (!fields.every(input) || !button()) fail("工厂端缺少查询控件");
      if (cmd.kind === "ready") return {rows:[]};
      if (orders) {
        const time = () => one(visible(".el-select").filter(e => text(e) === "推送时间"));
        if (!time()) {
          const box = one(visible(".el-select").filter(e => text(e) === "付款时间"));
          if (!box) fail("无法核实订单查询时间类型");
          (box.querySelector(".el-select__wrapper") || box).click();
          const opt = await wait(() => one(visible(".el-select-dropdown__item").filter(e => text(e) === "推送时间")), "无法选择推送时间");
          opt.click();
          await wait(time,"推送时间未生效");
        }
      }
      const target = orders ? fields[0] : fields[cmd.kind === "code" ? 0 : 1];
      for (const name of fields) {
        const el = input(name);
        el.focus();
        el.value = name === target ? cmd.values.join(",") : "";
        el.dispatchEvent(new Event("input",{bubbles:true}));
        el.blur();
      }
      await sleep(450);
      await wait(idle,"查询页加载未完成");
      const rows = [];
      let total;
      for (let page=1;page<=500;page++) {
        guard();
        const control = page === 1 ? button() : one(visible(".el-pagination .btn-next:not([disabled])"));
        if (!control) fail("工厂端无法继续翻页");
        const req = pending = {page};
        control.click();
        await wait(() => req.error || (req.rows && idle()),"工厂端未收到查询结果");
        if (req.error) fail("工厂端查询结果或页码异常");
        pending = null;
        await sleep(200);
        rows.push(...req.rows);
        guard();
        if (orders) return {rows};
        const count = Number(document.body.innerText.match(/全部结果\s*[(（]\s*(\d+)/)?.[1]);
        if (!Number.isInteger(count) || (total !== undefined && total !== count)) fail("批次详情总数不明确或已变化");
        total = count;
        if (rows.length === total) return {rows};
        if (rows.length > total || !req.rows.length || req.rows.length !== req.size) fail("批次详情未读全");
      }
      fail("工厂端查询超出页数限制");
    } finally { pending = null }
  };
  window.fgReady = () => Boolean(document.body && button() && input(orders ? "订单查询，" : "条码，") &&
    !visible(".el-loading-mask,.el-button.is-loading").length);
})();
