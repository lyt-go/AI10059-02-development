import { $, api, notify } from "../desk/client.js";

const fmt = (n) => Number(n || 0).toLocaleString("zh-CN");
const CAT_CLASS = { 旧文档发起: "old", 最终文档所需: "final", 坐席后加载: "post" };
let currentRound = null;
let offline = false;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(label, onClick, secondary = true) {
  const btn = el("button", secondary ? "secondary" : "");
  btn.type = "button";
  btn.textContent = label;
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await onClick();
    } catch (err) {
      notify(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });
  return btn;
}

function badge(category) {
  return el("span", `badge ${CAT_CLASS[category] || ""}`, category);
}

/* ---------- 核对路径：三轮录制 ---------- */

async function refreshRounds() {
  const data = await api("/api/first-screen/rounds");
  const wrap = $("rounds");
  wrap.replaceChildren();
  const table = el("table");
  const head = el("thead");
  const headRow = el("tr");
  for (const [label, cls] of [
    ["轮次", ""],
    ["核对路径", ""],
    ["状态", ""],
    ["导航数", "num"],
    ["首屏传输合计", "num"],
    ["坐席后加载", "num"],
    ["响应体合计（压缩前）", "num"],
    ["缓存命中", "num"],
    ["操作", ""],
  ]) {
    headRow.append(el("th", cls, label));
  }
  head.append(headRow);
  const body = el("tbody");
  for (const round of data.items) {
    const row = el("tr");
    row.append(el("td", "", `#${round.id} ${round.name}`));
    row.append(el("td", "", round.path));
    row.append(el("td", "", round.status));
    row.append(el("td", "num", String(round.totals.导航数)));
    row.append(el("td", "num", fmt(round.totals.首屏传输合计)));
    row.append(el("td", "num", fmt(round.totals.坐席后传输)));
    row.append(el("td", "num", fmt(round.totals.首屏响应体合计)));
    row.append(el("td", "num", String(round.totals.缓存命中)));
    const ops = el("td");
    ops.append(
      button("明细", () => showRound(round.id)),
      document.createTextNode(" "),
      button("导出CSV", () => {
        window.location.href = `/api/first-screen/rounds/${round.id}/export`;
      }),
    );
    if (round.status === "录制中") {
      ops.append(
        document.createTextNode(" "),
        button("结束录制（关闭标签页）", async () => {
          const res = await api(`/api/first-screen/rounds/${round.id}/close`, {});
          notify(res.message);
          await refreshRounds();
        }),
      );
    }
    row.append(ops);
    body.append(row);
  }
  table.append(head, body);
  wrap.append(table);
  $("record-hint").hidden = !data.items.some((round) => round.status === "录制中");
}

/* ---------- 轮次明细：按导航归集的资源清单 ---------- */

async function showRound(roundId) {
  currentRound = roundId;
  const [report, reconcile] = await Promise.all([
    api(`/api/first-screen/rounds/${roundId}/report`),
    api(`/api/first-screen/rounds/${roundId}/reconcile`),
  ]);
  $("detail-section").hidden = false;
  $("detail-name").textContent = `#${report.round.id} ${report.round.name}（${report.round.path}）`;
  $("close-round").hidden = report.round.status !== "录制中";

  const summary = $("detail-summary");
  summary.replaceChildren();
  const big = el("p");
  big.append(
    el("span", "", "首屏传输合计 "),
    el("span", "big-number", fmt(report.totals.首屏传输合计)),
    el("span", "", " 字节"),
  );
  summary.append(big);
  summary.append(
    el(
      "p",
      "note",
      `坐席操作后加载 ${fmt(report.totals.坐席后传输)} 字节（不计入首屏合计） · ` +
        `响应体合计（压缩前，不计入流量） ${fmt(report.totals.首屏响应体合计)} 字节 · ` +
        `缓存命中 ${report.totals.缓存命中} 次`,
    ),
  );
  for (const note of report.notes) summary.append(el("p", "note", note));

  const navWrap = $("navigations");
  navWrap.replaceChildren();
  for (const nav of report.navigations) {
    const block = el("div", "nav-block");
    const title = el("h3");
    title.append(
      el("strong", "", `${nav.label} · ${nav.url}`),
      document.createTextNode(` ${nav.title} `),
      badge(nav.role),
    );
    block.append(title);
    block.append(
      el(
        "p",
        "note",
        `首屏小计 ${fmt(nav.subtotal.first_transfer)} 字节` +
          (nav.subtotal.post_transfer
            ? ` · 坐席后 ${fmt(nav.subtotal.post_transfer)} 字节`
            : "") +
          (nav.subtotal.cache ? ` · 缓存命中 ${nav.subtotal.cache} 次` : "") +
          (nav.subtotal.unreturned ? ` · 未交回采样 ${nav.subtotal.unreturned} 条` : ""),
      ),
    );
    const table = el("table");
    const head = el("thead");
    const headRow = el("tr");
    for (const [label, cls] of [
      ["资源", ""],
      ["类型", ""],
      ["类别", ""],
      ["响应体大小", "num"],
      ["实际传输量", "num"],
      ["缓存", ""],
      ["交回", ""],
    ]) {
      headRow.append(el("th", cls, label));
    }
    head.append(headRow);
    const body = el("tbody");
    for (const item of nav.items) {
      const row = el("tr");
      const url = el("td", "", item.url);
      url.title = item.event_id;
      row.append(url, el("td", "", item.type));
      const cat = el("td");
      cat.append(badge(item.category));
      row.append(
        cat,
        el("td", "num", fmt(item.body_size)),
        el("td", "num", item.from_cache ? "0（命中缓存）" : fmt(item.transfer_size)),
        el("td", "", item.from_cache ? "是" : "否"),
      );
      const returned = el("td");
      returned.append(
        item.returned ? document.createTextNode("已交回") : el("span", "badge warn", "未交回"),
      );
      row.append(returned);
      body.append(row);
    }
    table.append(head, body);
    block.append(table);
    navWrap.append(block);
  }

  const recWrap = $("reconcile");
  recWrap.replaceChildren();
  recWrap.append(
    reconcile.ok
      ? el("p", "ok-text", "核对通过：报告总数与同轮网络记录逐项一致")
      : el("p", "fail-text", `核对未通过：${reconcile.anomalies.join("；") || "总数对不上"}`),
  );
  const list = el("table");
  const recHead = el("thead");
  const recHeadRow = el("tr");
  for (const [label, cls] of [
    ["核对项", ""],
    ["报告总数", "num"],
    ["网络记录累加", "num"],
    ["记录条数", "num"],
    ["结果", ""],
  ]) {
    recHeadRow.append(el("th", cls, label));
  }
  recHead.append(recHeadRow);
  const recBody = el("tbody");
  for (const check of reconcile.checks) {
    const row = el("tr");
    row.title = check.event_ids.join("、") || "无记录";
    row.append(
      el("td", "", check.label),
      el("td", "num", fmt(check.report)),
      el("td", "num", fmt(check.records)),
      el("td", "num", String(check.event_count)),
    );
    const result = el("td");
    result.append(
      check.match ? el("span", "ok-text", "一致") : el("span", "fail-text", "不一致"),
    );
    row.append(result);
    recBody.append(row);
  }
  list.append(recHead, recBody);
  recWrap.append(list);
  $("detail-section").scrollIntoView({ behavior: "smooth", block: "start" });
}

/* ---------- 取件入口 ---------- */

const PIECE_LABELS = {};

async function refreshPickup() {
  const state = await api("/api/pickup/state");
  for (const piece of state.package) PIECE_LABELS[piece.piece] = piece.label;

  const quota = $("quota");
  quota.replaceChildren();
  quota.append(
    el("p", "", `当天剩余额度：${state.quota_remaining} 字节（服务端记录，领取时原子扣减）`),
  );

  const pack = $("package");
  pack.replaceChildren();
  pack.append(el("h3", "", `更新包构成（消费冷启动报告，合计 ${fmt(state.package_total)} 字节）`));
  const table = el("table");
  const head = el("thead");
  const headRow = el("tr");
  for (const [label, cls] of [
    ["包件", ""],
    ["来源导航", ""],
    ["来源记录", ""],
    ["实际传输量", "num"],
  ]) {
    headRow.append(el("th", cls, label));
  }
  head.append(headRow);
  const body = el("tbody");
  for (const piece of state.package) {
    const row = el("tr");
    row.append(
      el("td", "", piece.label),
      el("td", "", piece.source_nav || "—"),
      el("td", "", piece.source_event || "—"),
      el("td", "num", fmt(piece.transfer_size)),
    );
    body.append(row);
  }
  table.append(head, body);
  pack.append(table);

  const wrap = $("terminals");
  wrap.classList.toggle("is-offline", offline);
  wrap.replaceChildren();
  for (const terminal of state.terminals) {
    const card = el("div", "card");
    card.append(el("h3", "", `${terminal.name}（${terminal.note}）`));
    const dl = el("dl");
    const received = [...terminal.cache_pieces, ...terminal.delivered_pieces].map(
      (key) => PIECE_LABELS[key] || key,
    );
    const pendingText = terminal.pending_detail.length
      ? terminal.pending_detail
          .map((piece) => `${piece.label} ${fmt(piece.transfer_size)}`)
          .join(" + ")
      : "无";
    for (const [label, value] of [
      ["已缓存", terminal.cache_pieces.map((key) => PIECE_LABELS[key] || key).join("、") || "无"],
      ["实际已收代码", received.join("、") || "无"],
      ["待取件", pendingText],
      ["真实待传输量", `${fmt(terminal.needed_transfer)} 字节`],
      ["签收回传", terminal.receipt ? "已回传" : "未回传"],
    ]) {
      dl.append(el("dt", "", label), el("dd", "", value));
    }
    card.append(dl);
    const status = el("p", "terminal-status");
    status.append(
      terminal.can_work_offline
        ? el("span", "badge final", terminal.status)
        : terminal.can_claim
          ? el("span", "badge old", terminal.status)
          : el("span", "badge warn", terminal.status),
    );
    card.append(status);
    const actions = el("div", "controls terminal-actions");
    actions.append(
      button("领取更新", async () => {
        const res = await api("/api/pickup/claim", { terminal_id: terminal.id });
        notify(res.message);
        await refreshPickup();
      }),
      button("签收回传", async () => {
        const res = await api("/api/pickup/receipt", { terminal_id: terminal.id });
        notify(res.message);
        await refreshPickup();
      }),
    );
    card.append(actions);
    wrap.append(card);
  }
}

/* ---------- 事件绑定 ---------- */

$("start-round").addEventListener("click", async () => {
  try {
    const res = await api("/api/first-screen/rounds", {
      name: `实际采集 ${new Date().toLocaleString("zh-CN")}`,
      path: "实际导航采集",
    });
    notify(`第 ${res.round_id} 轮录制已开始：请从首页进入分类台，回来后结束录制`);
    await refreshRounds();
  } catch (err) {
    notify(err.message, true);
  }
});

$("export-round").addEventListener("click", () => {
  if (currentRound) window.location.href = `/api/first-screen/rounds/${currentRound}/export`;
});

$("close-round").addEventListener("click", async () => {
  if (!currentRound) return;
  try {
    const res = await api(`/api/first-screen/rounds/${currentRound}/close`, {});
    notify(res.message);
    $("close-round").hidden = true;
    await refreshRounds();
  } catch (err) {
    notify(err.message, true);
  }
});

$("toggle-offline").addEventListener("click", async () => {
  offline = !offline;
  $("toggle-offline").textContent = offline ? "恢复查看" : "模拟终端掉线";
  $("offline-cover").hidden = !offline;
  if (offline) {
    $("terminals").classList.add("is-offline");
    notify("终端已掉线：恢复后以服务端实际记录为准");
  } else {
    $("terminals").classList.remove("is-offline");
    try {
      await refreshPickup();
      notify("已恢复：状态按实际收到的代码重新核算");
    } catch (err) {
      notify(err.message, true);
    }
  }
});

$("reset-demo").addEventListener("click", async () => {
  try {
    const res = await api("/api/pickup/reset", {});
    notify(res.message);
    await refreshPickup();
  } catch (err) {
    notify(err.message, true);
  }
});

refreshRounds().catch((err) => notify(err.message, true));
refreshPickup().catch((err) => notify(err.message, true));
