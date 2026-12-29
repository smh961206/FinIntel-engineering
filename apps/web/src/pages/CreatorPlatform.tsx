import { accountIdentifier } from "./creatorConfig";
import { CopyValue } from "../components/CopyValue";
import type { Account } from "../api/creators";
import { CreatorLiveBadge, PlatformBadge } from "./creatorUi";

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
  active,
  children,
}: {
  account: Account;
  active: boolean;
  children: React.ReactNode;
}) {
  const identifier = accountIdentifier(account);
  return (
    <header className="flex min-w-0 items-center gap-1.5 p-3 @[360px]/account:gap-2 @[360px]/account:px-5 @[360px]/account:py-4">
      <h3 className="flex shrink-0 items-center [&_svg]:size-6">
        <PlatformBadge kind={account.platform} />
      </h3>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        {identifier && <Identifier {...identifier} />}
        {active && <CreatorLiveBadge account={account} />}
      </div>
      <div className="ml-auto flex shrink-0 items-center @max-[300px]/account:[&_button]:size-7">
        {children}
      </div>
    </header>
  );
}
