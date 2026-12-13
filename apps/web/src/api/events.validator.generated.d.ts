import type { FinIntelCommittedDomainEvent } from "./events.generated";

declare function validateDomainEvent(value: unknown): value is FinIntelCommittedDomainEvent;

export default validateDomainEvent;
