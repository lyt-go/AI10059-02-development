// 首屏录制探针：把本文档的资源计时作为网络事件上报，归属当前这一次导航。
// 跨文档跳转时，旧文档的事件留在旧导航，新文档另起导航编号；
// 未送达的批次留在本机，恢复后重发，服务端按事件编号去重，只记一次。
const OUTBOX_KEY = "first-screen-outbox-v1";
const COLLECT_URL = "/api/first-screen/collect";
const navClientId = crypto.randomUUID();

let interactedAt = null;
const markInteraction = () => {
  if (interactedAt === null) interactedAt = performance.now();
};
addEventListener("pointerdown", markInteraction, { once: true, capture: true });
addEventListener("keydown", markInteraction, { once: true, capture: true });

const TYPE_MAP = {
  script: "脚本",
  link: "样式",
  css: "样式",
  img: "图片",
  fetch: "接口",
  xmlhttprequest: "接口",
  beacon: "接口",
  font: "字体",
};

function buildPayload() {
  const events = [];
  const push = (entry, url, type) => {
    const transfer = Math.max(0, Math.round(entry.transferSize || 0));
    events.push({
      // 事件编号在同一文档内稳定：重发同一批不会产生第二条记录
      event_id: `${navClientId}|${url}|${Math.round(entry.startTime)}`,
      url,
      resource_type: type,
      body_size: Math.max(0, Math.round(entry.decodedBodySize || 0)),
      transfer_size: transfer,
      from_cache: transfer === 0,
      post_interaction: interactedAt !== null && entry.startTime >= interactedAt,
      returned: true,
    });
  };
  const nav = performance.getEntriesByType("navigation")[0];
  if (nav) push(nav, location.pathname + location.search, "文档");
  for (const entry of performance.getEntriesByType("resource")) {
    if (entry.name.includes("/api/first-screen/")) continue; // 探针自身不上账
    const url = entry.name.startsWith(location.origin)
      ? entry.name.slice(location.origin.length)
      : entry.name;
    push(entry, url, TYPE_MAP[entry.initiatorType] || "其他");
  }
  return {
    navigation: {
      client_id: navClientId,
      url: location.pathname + location.search,
      title: document.title,
    },
    events,
  };
}

function loadOutbox() {
  try {
    return JSON.parse(localStorage.getItem(OUTBOX_KEY)) || [];
  } catch {
    return [];
  }
}

function saveOutbox(items) {
  if (items.length) localStorage.setItem(OUTBOX_KEY, JSON.stringify(items));
  else localStorage.removeItem(OUTBOX_KEY);
}

let flushing = false;
async function flush(useBeacon = false) {
  if (flushing) return;
  flushing = true;
  try {
    const queue = loadOutbox();
    queue.push(buildPayload());
    const remaining = [];
    for (const payload of queue) {
      const body = JSON.stringify(payload);
      try {
        if (useBeacon) {
          const ok = navigator.sendBeacon(
            COLLECT_URL,
            new Blob([body], { type: "application/json" }),
          );
          if (!ok) remaining.push(payload);
        } else {
          // 没有进行中的轮次或轮次已结束时，服务端会拒收，这一批就此放下
          await fetch(COLLECT_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body,
            keepalive: true,
          });
        }
      } catch {
        remaining.push(payload); // 传输中断：留在本机，恢复后重发
      }
    }
    saveOutbox(remaining);
  } finally {
    flushing = false;
  }
}

addEventListener("load", () => setTimeout(() => flush(), 1500));
addEventListener("pagehide", () => flush(true));
addEventListener("online", () => flush());
