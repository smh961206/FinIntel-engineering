// 先排除相同首尾，再用最长公共子序列对齐中间内容。超长输入按整块替换，限制内存。
export function changes(before: string[], after: string[]) {
  let start = 0,
    end = before.length,
    nextEnd = after.length;
  while (start < end && before[start] === after[start]) start++;
  while (end > start && nextEnd > start && before[end - 1] === after[nextEnd - 1]) {
    end--;
    nextEnd--;
  }
  const width = nextEnd - start + 1;
  const size = width * (end - start + 1);
  const blocks: { old: string[]; added: string[]; common: string[] }[] = [];
  let a = start,
    b = start;
  function block(i: number, j: number, length: number) {
    blocks.push({
      old: before.slice(a, i),
      added: after.slice(b, j),
      common: before.slice(i, i + length),
    });
    a = i + length;
    b = j + length;
  }
  if (start) blocks.push({ old: [], added: [], common: before.slice(0, start) });
  if (size <= 500_000 && start < end && start < nextEnd) {
    const lengths = new Uint32Array(size);
    const index = (i: number, j: number) => (i - start) * width + j - start;
    for (let i = end - 1; i >= start; i--) {
      for (let j = nextEnd - 1; j >= start; j--) {
        const k = index(i, j);
        lengths[k] =
          before[i] === after[j]
            ? 1 + (lengths[k + width + 1] ?? 0)
            : Math.max(lengths[k + width] ?? 0, lengths[k + 1] ?? 0);
      }
    }
    let i = start,
      j = start;
    while (i < end && j < nextEnd) {
      const k = index(i, j);
      if (before[i] === after[j]) {
        let length = 1;
        while (i + length < end && j + length < nextEnd && before[i + length] === after[j + length])
          length++;
        block(i, j, length);
        i = a;
        j = b;
      } else if ((lengths[k + width] ?? 0) >= (lengths[k + 1] ?? 0)) i++;
      else j++;
    }
  }
  block(end, nextEnd, before.length - end);
  return blocks;
}
