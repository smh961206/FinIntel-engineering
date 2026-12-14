import type { FinIntelCommittedDomainEvent } from "../api/events.generated";
import { domainEventTopics, type DomainEventTopic } from "../api/events.topics.generated";
import validateDomainEvent from "../api/events.validator.generated.js";

export type DomainEvent = FinIntelCommittedDomainEvent;

export function domainEventName(topic: DomainEventTopic): DomainEventTopic {
  return topic;
}

export function parseDomainEvent(raw: string): DomainEvent | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  return validateDomainEvent(parsed) ? parsed : null;
}

export function isDomainEventTopic(value: string): value is DomainEventTopic {
  return (domainEventTopics as readonly string[]).includes(value);
}

export { domainEventTopics };
