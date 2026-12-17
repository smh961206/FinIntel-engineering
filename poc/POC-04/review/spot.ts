(() => {
  function need<T>(value: T | null | undefined): T {
    if (value == null) throw new Error("页面字段缺失");
    return value;
  }
  const main = need(document.querySelector("main"));
  const key = "poc04-spot-" + main.id;
  const cards = Array.from(main.querySelectorAll("article"));
  const status = need(document.querySelector("[role=status]"));
  type RecordRow = { choice: string; note: string };
  let previous: string | null = null;
  const rows: Partial<Record<string, RecordRow>> = {};
  let blocked = false;
  try {
    previous = localStorage.getItem(key);
    if (previous) {
      const saved: unknown = JSON.parse(previous);
      if (!saved || typeof saved !== "object") throw new Error();
      for (const [id, value] of Object.entries(
        saved as Record<string, unknown>,
      )) {
        if (
          !value ||
          typeof value !== "object" ||
          !("choice" in value) ||
          !("note" in value) ||
          typeof value.choice !== "string" ||
          typeof value.note !== "string" ||
          !["", "已纠正", "确认候选", "存疑"].includes(value.choice)
        )
          throw new Error();
        rows[id] = { choice: value.choice, note: value.note };
      }
    }
  } catch {
    blocked = true;
    status.textContent = "本地存储不可用，请导出记录";
  }
  function draw() {
    const counts = [0, 0, 0];
    cards.forEach((card) => {
      const row = rows[need(card.dataset.key)];
      card.querySelectorAll("button").forEach((button, i) => {
        const selected = button.textContent === row?.choice && i < 3;
        button.setAttribute("aria-pressed", String(selected));
        if (selected) counts[i]++;
      });
    });
    need(document.querySelector("#summary")).textContent =
      `已判定 ${counts[0] + counts[1]} / ${cards.length} 确认 ${counts[0]} 纠正 ${counts[1]} 存疑 ${counts[2]}`;
  }
  function save() {
    draw();
    if (blocked) return;
    try {
      if (localStorage.getItem(key) !== previous) throw new Error();
      const raw = JSON.stringify(rows);
      localStorage.setItem(key, raw);
      previous = raw;
      status.textContent = "已保存";
    } catch {
      blocked = true;
      status.textContent = "保存冲突或失败，请导出当前记录";
    }
  }
  cards.forEach((card) => {
    const id = need(card.dataset.key);
    const row = (rows[id] ??= { choice: "", note: "" });
    const input = need(card.querySelector("textarea"));
    input.value = row.note;
    input.oninput = () => {
      row.note = input.value;
      row.choice = "";
      save();
    };
    card.querySelectorAll("button").forEach(
      (button, i) =>
        (button.onclick = () => {
          if ((i === 1 || i === 2) && !input.value.trim()) {
            input.focus();
            status.textContent = "请填写修正或疑点";
            return;
          }
          if (i === 0 && input.value.trim()) {
            status.textContent = "请先清空修正或疑点";
            return;
          }
          row.choice = i === 3 ? "" : button.textContent || "";
          save();
        }),
    );
  });
  draw();
  need(document.querySelector<HTMLButtonElement>("#next")).onclick = () => {
    const card = cards.find((c) => !rows[need(c.dataset.key)]?.choice);
    if (card) card.scrollIntoView();
    else status.textContent = "已遍历，请检查存疑项并导出";
  };
  need(document.querySelector<HTMLButtonElement>("#export")).onclick = () => {
    const md = [
      "# POC-04 人工重点抽检",
      "机器辅助，不能作为独立真值。",
      main.id,
      new Date().toISOString(),
      need(document.querySelector("#summary")).textContent,
      ...cards.map((c) => {
        const id = need(c.dataset.key),
          r = need(rows[id]);
        return (
          "## " +
          id +
          " " +
          (r.choice || "待检") +
          "\n\n" +
          r.note
            .split("\n")
            .map((line) => "    " + line)
            .join("\n")
        );
      }),
    ].join("\n\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
    a.download = "POC04-重点抽检.md";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
})();
