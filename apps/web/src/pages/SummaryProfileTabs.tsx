import { TabsList, TabsTrigger } from "../components/ui/tabs";
import {
  defaultEdition,
  summaryProfiles,
  legacyEditions,
  manualEditions,
  replayLabel,
} from "./summaryProfiles";

export function SummaryProfileTabs({
  replayPhase,
  disabled,
  errorId,
}: {
  replayPhase?: string;
  disabled?: boolean;
  errorId?: string | undefined;
}) {
  const replay = replayPhase !== undefined;
  const legacy = replayPhase && legacyEditions.includes(replayPhase);
  return (
    <TabsList
      aria-describedby={errorId}
      aria-label={replay ? "回放阶段" : "请求画像"}
      className={legacy ? "grid grid-cols-4 @lg:grid-cols-5" : "grid grid-cols-4"}
    >
      {summaryProfiles.map(([key, label, Icon]) => (
        <TabsTrigger
          key={key}
          value={replay ? label : key}
          disabled={disabled || (replay && !manualEditions.includes(label))}
          {...(replayPhase === "" && label === defaultEdition ? { tabIndex: 0 } : {})}
          className="px-1 text-xs data-[state=active]:disabled:opacity-100 sm:px-2.5 sm:text-sm"
        >
          <Icon aria-hidden className="hidden size-3.5 shrink-0 sm:block" />
          <span className="truncate">{label}</span>
        </TabsTrigger>
      ))}
      {legacy && (
        <TabsTrigger
          value={replayPhase}
          className="col-span-4 px-1 text-xs @lg:col-span-1 sm:text-sm"
        >
          {replayLabel(replayPhase)}
        </TabsTrigger>
      )}
    </TabsList>
  );
}
