#!/usr/bin/env node
// Read-only Remotion source scanner. Prints JSON: compositions, sequences,
// audio refs, numeric constants, interpolate call sites, and element ids.
// Uses the @babel/parser already shipped with the local Remotion install.
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));

function loadParser() {
  const candidates = [];
  if (process.env.CUTLINE_BABEL_PARSER) candidates.push(process.env.CUTLINE_BABEL_PARSER);
  candidates.push(
    path.resolve(here, "../../../pipeline/engines/experiments/remotion/node_modules/@babel/parser"),
    path.resolve(here, "../../../pipeline/engines/experiments/hybrid-test/remotion/node_modules/@babel/parser"),
    path.resolve(here, "../../node_modules/@babel/parser"),
  );
  for (const candidate of candidates) {
    try {
      if (fs.existsSync(candidate)) return require(candidate);
      return require(candidate);
    } catch (_) { /* try next */ }
  }
  try {
    return require("@babel/parser");
  } catch (err) {
    const error = new Error("Cannot load @babel/parser. Set CUTLINE_BABEL_PARSER to its package directory.");
    error.exitCode = 3;
    throw error;
  }
}

const entry = process.argv[2];
if (!entry) {
  console.error(JSON.stringify({ ok: false, error: "usage: remotion_scan.mjs <entry.jsx>" }));
  process.exit(2);
}

let parser;
try {
  parser = loadParser();
} catch (err) {
  console.error(JSON.stringify({ ok: false, error: err.message }));
  process.exit(err.exitCode || 3);
}

let source;
try {
  source = fs.readFileSync(entry, "utf8");
} catch (err) {
  console.error(JSON.stringify({ ok: false, error: `Cannot read ${entry}: ${err.message}` }));
  process.exit(2);
}

let ast;
try {
  ast = parser.parse(source, {
    sourceType: "module",
    errorRecovery: false,
    plugins: ["jsx", "typescript", "decorators-legacy", "classProperties", "optionalChaining"],
  });
} catch (err) {
  console.error(JSON.stringify({ ok: false, error: `Parse error in ${entry}: ${err.message}` }));
  process.exit(2);
}

const lineOf = (node) => (node?.loc?.start?.line ?? 1);

function walk(node, fn) {
  if (!node || typeof node !== "object") return;
  if (Array.isArray(node)) {
    for (const child of node) walk(child, fn);
    return;
  }
  if (typeof node.type === "string") fn(node);
  for (const key of Object.keys(node)) {
    if (key === "loc" || key === "start" || key === "end" || key.endsWith("Comments")) continue;
    const child = node[key];
    if (child && typeof child === "object") walk(child, fn);
  }
}

function unwrap(node) {
  let cur = node;
  while (cur && (cur.type === "TSAsExpression" || cur.type === "TSSatisfiesExpression" || cur.type === "ParenthesizedExpression")) {
    cur = cur.expression;
  }
  return cur;
}

const consts = {};
walk(ast, (node) => {
  if (node.type === "VariableDeclarator" && node.id?.type === "Identifier" && node.init) {
    const value = evalNumeric(node.init, consts);
    if (value !== null) consts[node.id.name] = value;
  }
});

function evalNumeric(node, env) {
  node = unwrap(node);
  if (!node) return null;
  if (node.type === "NumericLiteral") return node.value;
  if (node.type === "UnaryExpression" && (node.operator === "-" || node.operator === "+")) {
    const v = evalNumeric(node.argument, env);
    if (v === null) return null;
    return node.operator === "-" ? -v : v;
  }
  if (node.type === "Identifier") {
    if (Object.prototype.hasOwnProperty.call(env, node.name)) return env[node.name];
    return null;
  }
  if (node.type === "BinaryExpression") {
    const a = evalNumeric(node.left, env);
    const b = evalNumeric(node.right, env);
    if (a === null || b === null) return null;
    switch (node.operator) {
      case "+": return a + b;
      case "-": return a - b;
      case "*": return a * b;
      case "/": return b === 0 ? null : a / b;
      case "%": return b === 0 ? null : a % b;
      default: return null;
    }
  }
  if (node.type === "CallExpression" && node.callee?.type === "MemberExpression" &&
      node.callee.object?.name === "Math" && ["max", "min", "round", "floor", "ceil"].includes(node.callee.property?.name)) {
    const args = node.arguments.map((arg) => evalNumeric(arg, env));
    if (args.some((v) => v === null)) return null;
    return Math[node.callee.property.name](...args);
  }
  return null;
}

function exprText(node) {
  if (!node) return null;
  return source.slice(node.start, node.end).slice(0, 160);
}

function stringValue(node) {
  node = unwrap(node);
  if (!node) return null;
  if (node.type === "StringLiteral") return node.value;
  if (node.type === "TemplateLiteral" && node.expressions.length === 0) {
    return node.quasis.map((q) => q.value.cooked ?? q.value.raw).join("");
  }
  return null;
}

function staticFileValue(node) {
  node = unwrap(node);
  if (!node) return null;
  const direct = stringValue(node);
  if (direct !== null) return direct;
  if (node.type === "CallExpression" && node.callee?.name === "staticFile" && node.arguments.length) {
    return stringValue(node.arguments[0]);
  }
  return null;
}

function jsxName(el) {
  const name = el.openingElement?.name;
  if (!name) return null;
  if (name.type === "JSXIdentifier") return name.name;
  if (name.type === "JSXMemberExpression") {
    const obj = name.object?.name || "";
    const prop = name.property?.name || "";
    return `${obj}.${prop}`;
  }
  return null;
}

function getAttr(el, attrName) {
  for (const attr of el.openingElement.attributes || []) {
    if (attr.type !== "JSXAttribute") continue;
    const name = attr.name?.name;
    if (name !== attrName) continue;
    if (!attr.value) return { kind: "boolean", value: true };
    if (attr.value.type === "StringLiteral") return { kind: "string", value: attr.value.value };
    if (attr.value.type === "JSXExpressionContainer") {
      const expr = unwrap(attr.value.expression);
      return { kind: "expr", node: expr, text: exprText(expr), string: stringValue(expr), numeric: evalNumeric(expr, consts) };
    }
  }
  return null;
}

const compositions = [];
const sequences = [];
const audio = [];
const interpolates = [];
const elements = [];

walk(ast, (node) => {
  if (node.type !== "JSXElement") return;
  const name = jsxName(node);
  const line = lineOf(node);
  if (name === "Composition") {
    const idAttr = getAttr(node, "id");
    const compAttr = getAttr(node, "component");
    const durAttr = getAttr(node, "durationInFrames");
    compositions.push({
      id: idAttr?.value ?? idAttr?.string ?? null,
      component: compAttr?.text ?? compAttr?.string ?? null,
      durationInFrames: durAttr?.numeric ?? durAttr?.value ?? null,
      durationRaw: durAttr?.text ?? null,
      fps: getAttr(node, "fps")?.numeric ?? getAttr(node, "fps")?.value ?? null,
      width: getAttr(node, "width")?.numeric ?? getAttr(node, "width")?.value ?? null,
      height: getAttr(node, "height")?.numeric ?? getAttr(node, "height")?.value ?? null,
      line,
    });
  } else if (name === "Sequence" || name === "Series.Sequence") {
    const fromAttr = getAttr(node, "from");
    const durAttr = getAttr(node, "durationInFrames");
    const nameAttr = getAttr(node, "name");
    sequences.push({
      from: fromAttr?.numeric ?? fromAttr?.value ?? 0,
      fromRaw: fromAttr?.text ?? null,
      durationInFrames: durAttr?.numeric ?? durAttr?.value ?? null,
      durationRaw: durAttr?.text ?? null,
      name: nameAttr?.value ?? nameAttr?.string ?? null,
      line,
    });
  } else if (name === "Audio") {
    const srcAttr = getAttr(node, "src");
    audio.push({
      src: staticFileValue(srcAttr?.node) ?? srcAttr?.string ?? null,
      srcRaw: srcAttr?.text ?? null,
      line,
    });
  }
  const idAttr = getAttr(node, "id");
  if (idAttr && typeof idAttr.value === "string") {
    elements.push({ tag: name, id: idAttr.value, line });
  }
});

walk(ast, (node) => {
  if (node.type === "CallExpression" && node.callee?.type === "Identifier" && /interpolate/i.test(node.callee.name)) {
    interpolates.push({ callee: node.callee.name, line: lineOf(node), text: exprText(node) });
  }
  if (node.type === "CallExpression" && node.callee?.type === "Identifier" && node.callee.name === "useCurrentFrame") {
    // recorded only through interpolate call sites / line map
  }
});

// Resolve composition defaults through imported component constants is not
// attempted here; literal or local-constant values cover standard Roots.
for (const comp of compositions) {
  if (comp.fps === null) comp.fps = 30;
  if (comp.width === null) comp.width = 1920;
  if (comp.height === null) comp.height = 1080;
}

const result = {
  ok: true,
  entry: path.basename(entry),
  compositions,
  sequences,
  audio,
  interpolates,
  elements,
  consts,
};
process.stdout.write(JSON.stringify(result, null, 2) + "\n");
