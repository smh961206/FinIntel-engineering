import type { CredentialPlatform } from "../api/credentials";

export function PlatformLogo({
  platform,
  compact = false,
}: {
  platform: CredentialPlatform;
  compact?: boolean;
}) {
  const className = compact ? "size-5 shrink-0 rounded-[5px]" : "size-9 shrink-0 rounded-lg";
  return platform === "bilibili" ? (
    <svg aria-hidden="true" viewBox="0 0 36 36" className={className}>
      <rect width="36" height="36" fill="#FB7299" />
      <g stroke="white" strokeWidth="2.2" fill="none" strokeLinecap="round">
        <path d="m12 7 4 4m8-4-4 4" />
        <rect x="6.5" y="11" width="23" height="16.5" rx="4" />
        <path d="M13.5 17.5v3.6m9-3.6v3.6" strokeWidth="2.8" />
      </g>
    </svg>
  ) : (
    <svg aria-hidden="true" viewBox="0 0 36 36" className={className}>
      <rect width="36" height="36" fill="#161823" />
      {["#25F4EE", "#FE2C55", "#FFF"].map((fill, index) => (
        <path
          key={fill}
          fill={fill}
          transform={["translate(-1 -1)", "translate(1 1)", ""][index]}
          d="M18 7h4a6 6 0 0 0 6 6v4a10 10 0 0 1-6-2v7a7 7 0 1 1-7.9-6.94v4.12A3 3 0 1 0 18 22Z"
        />
      ))}
    </svg>
  );
}
