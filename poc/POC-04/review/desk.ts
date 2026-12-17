"use strict";
type Group = "assist" | "blind" | "chart";
type State = "draft" | "later" | "done" | "todo";
interface Row {
  key: string;
  status: State;
}
interface Progress {
  rev: number;
  groups: Record<Group, { phase: number; total: number; rows: Row[] }>;
}
interface Detail {
  rev: number;
  phase: number;
  prompt: string;
  values: string[];
  note: string;
  fields: string[];
  hint: string;
  previous: string[][];
}
const $ = (id: string) => {
  const node = document.getElementById(id);
  if (!node) throw new Error("缺少页面元素 " + id);
  return node;
};
const el = <K extends keyof HTMLElementTagNameMap>(tag: K, text = "") => {
  const e = document.createElement(tag);
  e.textContent = text;
  return e;
};
const names: Record<Group, string> = {
  assist: "AI 辅助",
  blind: "独立盲听",
  chart: "图表复核",
};
const states: Record<State, string> = {
  todo: "待复核",
  draft: "草稿",
  later: "稍后复核",
  done: "已确认",
};
const phases = ["第一轮", "第二轮", "分歧仲裁"];
const token =
  document.querySelector<HTMLMetaElement>("meta[name=desk]")?.content ?? "";
const audio = new Audio(),
  canvas = $("wave") as HTMLCanvasElement,
  photo = $("photo") as HTMLImageElement,
  frame = $("frame");
let data: Progress,
  detail: Detail | undefined,
  group: Group = "assist",
  key = "",
  fields: (HTMLTextAreaElement | HTMLInputElement)[] = [],
  note: HTMLInputElement;
let url = "",
  busy = false,
  dirty = false,
  timer = 0,
  writing: Promise<void> | undefined,
  peaks: number[] = [],
  zoom = 1,
  stale = false;
const current = () => data.groups[group];
const remember = (s: string) => localStorage.setItem("poc04-desk:" + group, s);
const statusText = (s: string) => ($("status").textContent = s);
function fail(error: unknown) {
  $("error").hidden = false;
  $("error").textContent =
    error instanceof Error
      ? error.message
      : "本机服务不可用，请重新启动复核台。";
  statusText(dirty ? "未保存" : "请检查");
}
async function api(path: string, body?: unknown) {
  const r = await fetch("/" + path, {
    method: body ? "POST" : "GET",
    headers: { "X-Desk": token, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    const msg: unknown = await r.json();
    throw new Error(typeof msg === "string" ? msg : "连接失效，请刷新页面。");
  }
  return r;
}
function button(text: string, fn: () => void, cls = "") {
  const b = el("button", text);
  b.className = cls;
  b.onclick = fn;
  return b;
}
function renderNav() {
  $("groups").replaceChildren();
  for (const g of Object.keys(names) as Group[]) {
    const { rows, phase, total } = data.groups[g],
      done = rows.filter((r) => r.status === "done").length;
    const b = button(names[g], () => void go(g), g === group ? "active" : "");
    const meter = el("progress");
    meter.max = rows.length || 1;
    meter.value = rows.length ? done : 1;
    b.append(
      el(
        "span",
        phase === 2 && rows.length === done
          ? "已完成"
          : phase === 2
            ? `仲裁 ${done}/${rows.length}`
            : `${done} / ${total}`,
      ),
      meter,
    );
    $("groups").append(b);
  }
  const { rows, phase } = current();
  $("round").textContent = phases[phase];
  const filter = ($("filter") as HTMLSelectElement).value;
  $("list").replaceChildren();
  rows.forEach((row, i) => {
    if (
      filter &&
      (filter === "open" ? row.status === "done" : row.status !== filter)
    )
      return;
    const b = button(
      String(i + 1).padStart(2, "0") + "   " + row.key,
      () => void go(group, row.key),
      "row " + row.status + (key === row.key ? " active" : ""),
    );
    b.append(el("b", states[row.status]));
    $("list").append(b);
  });
  if (!$("list").childElementCount)
    $("list").append(el("small", "没有对应条目"));
}
$("filter").onchange = renderNav;
function changed() {
  dirty = true;
  statusText("正在编辑");
  clearTimeout(timer);
  timer = window.setTimeout(() => {
    void flush().catch(fail);
  }, 480);
}
async function flush(state: State = "draft"): Promise<void> {
  clearTimeout(timer);
  if (writing) await writing;
  if (stale) throw new Error("其他窗口更新了进度，请复制当前输入后刷新。");
  if (!detail || (!dirty && state === "draft")) return;
  const before = current().phase;
  const payload = {
    key,
    group,
    phase: detail.phase,
    rev: data.rev,
    status: state,
    note: note.value,
    values: fields.map((f) => f.value),
  };
  dirty = false;
  statusText("保存中…");
  const save = async () => {
    try {
      data = (await (await api("save", payload)).json()) as Progress;
      if (before !== current().phase) remember("");
      $("error").hidden = true;
      statusText(dirty ? "正在编辑" : "✓ 已保存到本机");
      renderNav();
    } catch (e) {
      dirty = true;
      if (e instanceof Error && e.message.includes("进度已更新")) stale = true;
      throw e;
    }
  };
  writing = save();
  try {
    await writing;
  } finally {
    writing = undefined;
  }
}
window.addEventListener("beforeunload", (e) => {
  if (dirty || writing) {
    e.preventDefault();
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden && dirty) void flush().catch(fail);
});
function editor(d: Detail) {
  const box = $("form");
  box.replaceChildren();
  fields = [];
  function field(title: string, extra?: HTMLElement) {
    const head = el("div", title);
    head.className = "fieldhead";
    if (extra) head.append(extra);
    box.append(head);
  }
  function input(text: string, placeholder: string) {
    const i = el("input");
    i.value = text;
    i.placeholder = placeholder;
    i.setAttribute("aria-label", placeholder);
    i.oninput = changed;
    return i;
  }
  if (group !== "chart") {
    const t = el("textarea");
    t.rows = 4;
    t.value = d.values[0];
    t.placeholder = "逐字输入听到的内容，保留口误和重复…";
    t.setAttribute("aria-label", "听写稿");
    t.oninput = changed;
    field(
      group === "assist" ? "核对 AI 初稿" : "人工听写",
      group === "assist"
        ? button(
            "恢复初稿",
            () => {
              if (
                t.value !== d.hint &&
                confirm("恢复原始 AI 初稿？当前编辑的文字将被替换。")
              ) {
                t.value = d.hint;
                t.dispatchEvent(new Event("input"));
              }
            },
            "minor",
          )
        : undefined,
    );
    box.append(t);
    fields.push(t);
    const terms = input(d.values[1], "用顿号分隔，例如 沪深三百、贵州茅台");
    field(
      "金融实体",
      button(
        "无金融实体",
        () => {
          terms.value = "无";
          changed();
        },
        "minor",
      ),
    );
    box.append(terms);
    const pick = button(
      "添加选中文字",
      () => {
        const term = t.value.slice(t.selectionStart, t.selectionEnd).trim();
        if (!term) {
          t.focus();
          return;
        }
        const old =
          terms.value === "无" || !terms.value.trim()
            ? []
            : terms.value.split("、");
        terms.value = [...new Set([...old, term])].join("、");
        changed();
      },
      "minor",
    );
    pick.disabled = true;
    t.onselect = () => {
      pick.disabled = t.selectionStart === t.selectionEnd;
    };
    pick.onmousedown = (e) => e.preventDefault();
    const helper = el("div");
    helper.className = "helper";
    helper.append(pick, el("small", "选中稿中的公司、指数或基金名称后添加"));
    box.append(helper);
    if (group === "assist") {
      const chips = el("div");
      chips.className = "helper";
      const render = () => {
        const matches = Array.from(
          t.value.matchAll(
            /[+-]?\d+(?:[.,]\d+)*(?:[%万亿点元倍年日月])?|[A-Za-z]{2,}/g,
          ),
        );
        chips.replaceChildren();
        if (matches.length) chips.append(el("small", "重点核对"));
        for (const match of matches.slice(0, 18)) {
          const start = match.index;
          chips.append(
            button(
              match[0],
              () => {
                t.focus();
                t.setSelectionRange(start, start + match[0].length);
              },
              "minor",
            ),
          );
        }
      };
      t.addEventListener("input", render);
      render();
      box.append(chips);
    }
    fields.push(terms);
  } else {
    field("按图填写读数");
    d.fields.forEach((title, i) => {
      const row = el("label");
      row.className = "numbers";
      const n = input(d.values[i * 2], "读数"),
        u = input(d.values[i * 2 + 1], "单位或未标");
      fields.push(n, u);
      row.append(el("span", title), n, u);
      box.append(row);
    });
  }
  note = input(d.note, "备注或不确定处（选填）");
  note.maxLength = 500;
  note.style.marginTop = "12px";
  box.append(note);
  $("hints").hidden = !d.previous.length;
  $("hints").removeAttribute("open");
  $("references").textContent =
    d.previous.map((v, i) => phases[i] + "  " + v.join(" · ")).join("\n") +
    "\n\n机器参考（需自行判断）\n" +
    d.hint;
}
function tick() {
  const dur = audio.duration || 30,
    sec = audio.currentTime;
  const fmt = (n: number) => "00:" + String(Math.floor(n)).padStart(2, "0");
  $("time").textContent = fmt(sec) + " / " + fmt(dur);
  $("head").style.left = String((100 * sec) / dur) + "%";
  $("play").textContent = audio.paused ? "▶" : "Ⅱ";
  draw();
}
function draw() {
  const w = canvas.clientWidth,
    h = canvas.clientHeight;
  if (!w || !peaks.length) return;
  const r = devicePixelRatio || 1;
  canvas.width = w * r;
  canvas.height = h * r;
  const c = canvas.getContext("2d");
  if (!c) return;
  c.scale(r, r);
  for (let i = 0; i < w; i += 4) {
    const v = Math.max(
      3,
      h * Math.sqrt(peaks[Math.floor((i / w) * peaks.length)]),
    );
    c.fillStyle =
      i / w < audio.currentTime / (audio.duration || 30)
        ? "#8af4c9"
        : "#529c9e";
    c.fillRect(i, (h - v) / 2, 2.5, v);
  }
}
async function playback() {
  if (audio.paused) {
    try {
      await audio.play();
    } catch {
      fail(new Error("无法播放，请检查音频。"));
    }
  } else audio.pause();
}
audio.ontimeupdate = tick;
audio.onplay = tick;
audio.onpause = tick;
audio.onloadedmetadata = tick;
$("play").onclick = () => void playback();
$("replay").onclick = () => {
  audio.pause();
  audio.currentTime = 0;
  void playback();
};
function seek(n: number) {
  audio.currentTime = Math.max(0, Math.min(n, audio.duration || 30));
  tick();
}
$("back").onclick = () => seek(audio.currentTime - 3);
$("forward").onclick = () => seek(audio.currentTime + 3);
canvas.onclick = (e) =>
  seek((e.offsetX / canvas.clientWidth) * (audio.duration || 30));
const speed = $("speed") as HTMLSelectElement;
speed.onchange = () => {
  audio.playbackRate = +speed.value;
  localStorage.setItem("poc04-speed", speed.value);
};
speed.value = localStorage.getItem("poc04-speed") || "1";
function fit(n: number) {
  if (!photo.naturalWidth) return;
  const x =
      (frame.scrollLeft + frame.clientWidth / 2) /
      Math.max(frame.scrollWidth, 1),
    y =
      (frame.scrollTop + frame.clientHeight / 2) /
      Math.max(frame.scrollHeight, 1);
  zoom = Math.max(1, Math.min(10, n));
  photo.style.width =
    String(
      zoom *
        Math.min(
          frame.clientWidth,
          (frame.clientHeight * photo.naturalWidth) / photo.naturalHeight,
        ),
    ) + "px";
  frame.scrollLeft = frame.scrollWidth * x - frame.clientWidth / 2;
  frame.scrollTop = frame.scrollHeight * y - frame.clientHeight / 2;
  $("scale").textContent = zoom.toFixed(1) + "×";
}
$("more").onclick = () => fit(zoom * 1.5);
$("less").onclick = () => fit(zoom / 1.5);
$("fit").onclick = () => fit(1);
$("expand").onclick = () => {
  $("expand").textContent = $("viewer").classList.toggle("big")
    ? "收起"
    : "放大查看";
  fit(1);
};
frame.onpointerdown = (e) => {
  frame.setPointerCapture(e.pointerId);
};
frame.onpointermove = (e) => {
  if (frame.hasPointerCapture(e.pointerId) && e.pointerType === "mouse") {
    frame.scrollLeft -= e.movementX;
    frame.scrollTop -= e.movementY;
  }
};
window.onresize = () => {
  draw();
  if (group === "chart") fit(zoom);
};
async function load(g: Group, wanted?: string) {
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  peaks = [];
  if (url) URL.revokeObjectURL(url);
  if (group !== g) ($("filter") as HTMLSelectElement).value = "";
  group = g;
  localStorage.setItem("poc04-group", g);
  const { rows, phase } = current();
  const saved = localStorage.getItem("poc04-desk:" + g);
  key =
    wanted ??
    rows.find((r) => r.key === saved && r.status !== "done")?.key ??
    rows.find((r) => r.status !== "done")?.key ??
    "";
  detail = undefined;
  renderNav();
  $("workspace").hidden = true;
  $("empty").hidden = !!key;
  if (!key) {
    $("empty").textContent = "本组已完成。可导出复核结果或切换其他任务。";
    if (g === "chart") {
      const m = (await (await api("chart-metrics")).json()) as {
        fields: number;
        OCR: number;
        Vision: number;
      };
      $("empty").append(
        el(
          "p",
          "人工读数 " +
            String(m.fields) +
            " 个 · OCR 命中 " +
            String(m.OCR) +
            " 个 · Vision 命中 " +
            String(m.Vision) +
            " 个。只核对数字出现，不代表单位和列名正确。",
        ),
      );
    }
    if (g === "blind") {
      const s = (await (await api("score")).json()) as {
        status: string;
        cer: number | null;
        entity_recall: number | null;
      };
      if (s.status === "scored" && s.cer !== null)
        $("empty").append(
          el(
            "p",
            "独立盲听字错率 " +
              (s.cer * 100).toFixed(2) +
              "% · 实体召回 " +
              (s.entity_recall == null
                ? "暂无"
                : (s.entity_recall * 100).toFixed(2) + "%"),
          ),
        );
    }
    return;
  }
  const [d, blob]: [Detail, Blob] = await Promise.all([
    api("item/" + g + "/" + key).then((r) => r.json() as Promise<Detail>),
    api("media/" + g + "/" + key).then((r) => r.blob()),
  ]);
  if (d.rev !== data.rev) {
    stale = true;
    throw new Error("其他窗口已更新，请刷新。");
  }
  const i = rows.findIndex((r) => r.key === key);
  $("title").textContent =
    g === "chart" ? "图表读数" : g === "assist" ? "听音校对" : "独立听写";
  $("key").textContent = key;
  $("position").textContent = `${i + 1} / ${rows.length}`;
  $("badge").textContent = names[g] + " · " + phases[phase];
  $("description").textContent =
    d.prompt ||
    (g === "assist"
      ? "听完后修正识别错误，重点检查数字、单位和否定词。此组不计入盲听评分。"
      : "按原话听写，保留重复和口误。请勿查阅机器稿或上一轮答案。");
  $("player").hidden = g === "chart";
  $("viewer").hidden = g !== "chart";
  $("workspace").hidden = false;
  $("viewer").classList.remove("big");
  $("expand").textContent = "放大查看";
  url = URL.createObjectURL(blob);
  if (g === "chart") {
    photo.src = url;
    await photo.decode();
    fit(1);
  } else {
    audio.src = url;
    audio.playbackRate = +speed.value;
    const bytes = await blob.arrayBuffer(),
      pcm = new Int16Array(bytes, 44);
    for (let j = 0; j < pcm.length; j += 1200) {
      let v = 0;
      for (let k = j; k < Math.min(j + 1200, pcm.length); k++)
        v = Math.max(v, Math.abs(pcm[k]));
      peaks.push(v / 32768);
    }
    tick();
  }
  editor(d);
  detail = d;
  remember(key);
  $("error").hidden = true;
  ($("prev") as HTMLButtonElement).disabled = i <= 0;
  $("next").textContent =
    phase !== 2 && rows.filter((r) => r.status !== "done").length === 1
      ? "确认并结束本轮"
      : "确认并继续 →";
  $("list")
    .querySelector(".active")
    ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  window.scrollTo(0, 0);
}
async function guard(fn: () => Promise<void>) {
  if (busy || stale) return;
  busy = true;
  $("workspace").inert = true;
  try {
    await fn();
  } catch (e) {
    fail(e);
  } finally {
    busy = false;
    $("workspace").inert = false;
  }
}
function go(g: Group, k?: string) {
  return guard(async () => {
    await flush();
    await load(g, k);
  });
}
$("prev").onclick = () => {
  const i = current().rows.findIndex((r) => r.key === key);
  if (i > 0) void go(group, current().rows[i - 1].key);
};
function advance(state: "done" | "later") {
  if (!detail) return;
  void guard(async () => {
    const { rows, phase } = current(),
      i = rows.findIndex((r) => r.key === key);
    const closing =
      state === "done" &&
      phase < 2 &&
      rows.every((r) => r.status === "done" || r.key === key);
    if (closing && !confirm("确认后本轮将锁定。请确保所有条目已核对。")) return;
    await flush(state);
    if (current().phase !== phase) {
      $("workspace").hidden = true;
      $("empty").hidden = false;
      audio.pause();
      detail = undefined;
      $("empty").replaceChildren(el("h2", phases[phase] + "已完成"));
      renderNav();
      if (!current().rows.length) {
        await load(group);
        return;
      }
      $("empty").append(
        el(
          "p",
          phase === 0
            ? "请间隔一段时间或换人完成第二轮。"
            : "仅显示两轮不一致的条目，请重新核实。",
        ),
        button(
          "进入" + phases[current().phase],
          () => void go(group),
          "primary",
        ),
      );
      return;
    }
    const order = [
      ...current().rows.slice(i + 1),
      ...current().rows.slice(0, i + 1),
    ];
    const next =
      order.find((r) => r.status === "todo" || r.status === "draft") ??
      order.find((r) => r.status === "later");
    await load(group, next?.key);
  });
}
$("next").onclick = () => advance("done");
$("later").onclick = () => advance("later");
$("guide").onclick = () => ($("manual") as HTMLDialogElement).showModal();
$("export").onclick = () =>
  void guard(async () => {
    await flush();
    const link = el("a");
    link.href = URL.createObjectURL(await (await api("export")).blob());
    link.download = "FinIntel-复核结果.md";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 3000);
  });
document.onkeydown = (e) => {
  if (
    !detail ||
    busy ||
    e.isComposing ||
    ($("manual") as HTMLDialogElement).open
  )
    return;
  if (e.key === "Escape" && $("viewer").classList.contains("big"))
    $("expand").click();
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
    e.preventDefault();
    advance("done");
    return;
  }
  if (group === "chart") return;
  if (e.altKey && ["ArrowLeft", "ArrowRight"].includes(e.key)) {
    e.preventDefault();
    seek(audio.currentTime + (e.key === "ArrowLeft" ? -3 : 3));
  }
  if (
    e.code === "Space" &&
    !e.repeat &&
    !(e.target as Element).closest("input,textarea,select,button,summary")
  ) {
    e.preventDefault();
    void playback();
  }
};
void guard(async () => {
  data = (await (await api("progress")).json()) as Progress;
  statusText("✓ 本机保存");
  const g = localStorage.getItem("poc04-group");
  await load(g === "blind" || g === "chart" ? g : "assist");
});
