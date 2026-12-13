import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import Ajv2020 from "ajv/dist/2020.js";
import addFormats from "ajv-formats";
import standaloneCode from "ajv/dist/standalone/index.js";

const webRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(webRoot, "../..");
const checkOnly = process.argv.includes("--check");
const outputRoot = checkOnly
  ? mkdtempSync(join(tmpdir(), "finintel-api-"))
  : join(webRoot, "src/api");
const openapiTypes = join(webRoot, "node_modules/.bin/openapi-typescript");
const eventSchemaPath = join(repoRoot, "schemas/events/event.schema.json");

function schemaToTypeScript(schema) {
  if ("const" in schema) {
    return JSON.stringify(schema.const);
  }
  if (Array.isArray(schema.enum)) {
    return schema.enum.map((value) => JSON.stringify(value)).join(" | ");
  }
  if (Array.isArray(schema.anyOf)) {
    return schema.anyOf.map(schemaToTypeScript).join(" | ");
  }
  if (Array.isArray(schema.oneOf)) {
    return schema.oneOf.map(schemaToTypeScript).join(" | ");
  }
  const types = Array.isArray(schema.type) ? schema.type : [schema.type];
  if (types.includes("null")) {
    const nonNullTypes = types.filter((value) => value !== "null");
    if (nonNullTypes.length === 0) {
      return "null";
    }
    return `${schemaToTypeScript({ ...schema, type: nonNullTypes })} | null`;
  }
  if (schema.type === "string") {
    return "string";
  }
  if (schema.type === "integer" || schema.type === "number") {
    return "number";
  }
  if (schema.type === "boolean") {
    return "boolean";
  }
  if (schema.type === "array") {
    return `Array<${schemaToTypeScript(schema.items ?? {})}>`;
  }
  if (schema.type === "object") {
    const required = new Set(schema.required ?? []);
    const properties = Object.entries(schema.properties ?? {}).map(([name, value]) => {
      const property = /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(name) ? name : JSON.stringify(name);
      return `${property}${required.has(name) ? "" : "?"}: ${schemaToTypeScript(value)};`;
    });
    return `{ ${properties.join(" ")} }`;
  }
  return "unknown";
}

try {
  mkdirSync(outputRoot, { recursive: true });
  execFileSync(
    openapiTypes,
    [join(repoRoot, "openapi.yaml"), "--output", join(outputRoot, "schema.ts")],
    { cwd: webRoot, stdio: "pipe" },
  );
  copyFileSync(eventSchemaPath, join(outputRoot, "event.schema.json"));
  const eventSchema = JSON.parse(readFileSync(eventSchemaPath, "utf8"));
  writeFileSync(
    join(outputRoot, "events.generated.ts"),
    [
      "/* Generated from schemas/events/event.schema.json. Do not edit. */",
      `export type FinIntelCommittedDomainEvent = ${schemaToTypeScript(eventSchema)};`,
      "",
    ].join("\n"),
  );
  const topics = eventSchema.oneOf.map((event) => event.properties.topic.const);
  writeFileSync(
    join(outputRoot, "events.topics.generated.ts"),
    [
      "/* Generated from schemas/events/event.schema.json. Do not edit. */",
      `export const domainEventTopics = ${JSON.stringify(topics, null, 2)} as const;`,
      "export type DomainEventTopic = (typeof domainEventTopics)[number];",
      "",
    ].join("\n"),
  );
  const ajv = new Ajv2020({
    allErrors: true,
    strict: false,
    code: { esm: true, source: true },
  });
  addFormats(ajv);
  const validateEvent = ajv.compile(eventSchema);
  writeFileSync(
    join(outputRoot, "events.validator.generated.js"),
    [
      "/* Generated from schemas/events/event.schema.json. Do not edit. */",
      standaloneCode(ajv, validateEvent),
      "",
    ].join("\n"),
  );

  if (checkOnly) {
    for (const file of [
      "schema.ts",
      "events.generated.ts",
      "events.topics.generated.ts",
      "events.validator.generated.js",
      "event.schema.json",
    ]) {
      const actual = readFileSync(join(webRoot, "src/api", file));
      const generated = readFileSync(join(outputRoot, file));
      if (!actual.equals(generated)) {
        throw new Error(`${file} is stale; run pnpm api:generate`);
      }
    }
    console.log("Generated API artifacts are current.");
  } else {
    console.log("Generated OpenAPI, event types and event schema.");
  }
} finally {
  if (checkOnly) {
    rmSync(outputRoot, { recursive: true, force: true });
  }
}
