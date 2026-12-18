import { Check, Copy } from "lucide-react";
import { useState } from "react";
import type { Account } from "../api/creators";
import { PlatformBadge } from "./creatorUi";

export function CopyValue({ label, value }: { label: string; value: string }) {
  const [result, setResult] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setResult("已复制");
    } catch {
      setResult("请手动复制");
    }
  }
  return (
    <button
      type="button"
      className="inline-flex shrink-0 items-center gap-1 rounded p-1 text-secondary hover:bg-accent-soft hover:text-accent"
      onClick={() => void copy()}
      onBlur={() => setResult("")}
      title={"复制" + label}
      aria-label={"复制" + label}
    >
      {result === "已复制" ? (
        <Check className="size-3.5 text-success" aria-hidden />
      ) : (
        <Copy className="size-3.5" aria-hidden />
      )}
      <span role="status" className="text-xs empty:hidden">
        {result}
      </span>
    </button>
  );
}

function Identifier({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex min-w-0 items-start gap-1 text-xs text-secondary @max-[300px]/account:gap-0">
      <span className="break-all leading-6 tabular-nums @max-[300px]/account:text-[11px]">
        {label} · {value}
      </span>
      <CopyValue label={label} value={value} />
    </div>
  );
}

export function PlatformHeader({
  account,
  children,
}: {
  account: Account;
  children: React.ReactNode;
}) {
  return (
    <header className="flex min-w-0 items-center gap-1.5 p-3 @[360px]/account:gap-2 @[360px]/account:px-5 @[360px]/account:py-4">
      <h3 className="flex shrink-0 items-center [&_svg]:size-6">
        <PlatformBadge kind={account.platform} />
      </h3>
      {account.platform === "bilibili" ? (
        <Identifier label="UID" value={account.external_id} />
      ) : account.douyin_handle ? (
        <Identifier label="抖音号" value={account.douyin_handle} />
      ) : null}
      <div className="ml-auto flex shrink-0 items-center @max-[300px]/account:[&_button]:size-7">
        {children}
      </div>
    </header>
  );
}
