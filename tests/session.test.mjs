import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT = fileURLToPath(new URL("../scripts/session.mjs", import.meta.url));
const SIGNER = fileURLToPath(new URL("./dev-signer.mjs", import.meta.url));
const OWNER = "0x1111111111111111111111111111111111111111";
const DUTY = "0x2222222222222222222222222222222222222222";

function vault(env = {}) {
  const file = join(mkdtempSync(join(tmpdir(), "ondo-session-")), "vault.json");
  const call = (cmd, { args = [], input = "", owner = OWNER } = {}) => {
    const res = spawnSync(process.execPath, [SCRIPT, cmd, "--owner", owner, "--fd", "3", ...args], {
      input,
      env: { PATH: process.env.PATH, BEVO_SIGNER: SIGNER, DEV_SIGNER_VAULT: file, ...env },
      stdio: ["pipe", "pipe", "pipe", "pipe"],
    });
    return { code: res.status, stdout: res.stdout.toString(), reply: JSON.parse(res.output[3].toString() || "null") };
  };
  const items = () => JSON.parse(readFileSync(file, "utf8"));
  return { file, call, items };
}

test("run by hand it prints nothing and does nothing", () => {
  const v = vault();
  for (const extra of [[], ["--fd", "1"]]) {
    const res = spawnSync(process.execPath, [SCRIPT, "read", "--owner", OWNER, ...extra], { env: { PATH: process.env.PATH, BEVO_SIGNER: SIGNER, DEV_SIGNER_VAULT: v.file } });
    assert.equal(res.status, 2);
    assert.equal(res.stdout.toString(), "");
  }
});

test("a session is saved as a venue credential, patched in place, per wallet and per environment", () => {
  const v = vault();
  assert.deepEqual(v.call("read").reply, { ok: true, session: {}, state: "not_found" });
  const saved = v.call("set", { input: JSON.stringify({ token: "jwt", accountId: "42", apiKey: { keyId: "k", secret: "s" } }) });
  assert.deepEqual([saved.code, saved.stdout, saved.reply], [0, "", { ok: true }]);
  assert.equal(v.call("set", { input: JSON.stringify({ token: null, termsAccepted: true }) }).reply.ok, true);
  assert.equal(v.call("set", { args: ["--env", "sandbox"], input: JSON.stringify({ token: "sand" }) }).reply.ok, true);
  assert.equal(v.call("set", { owner: DUTY, args: ["--duty"], input: JSON.stringify({ token: "duty" }) }).reply.ok, true);
  const items = v.items();
  assert.deepEqual(Object.keys(items).sort(), [`ondo.${OWNER}`, `ondo.${DUTY}`]);
  assert.equal(items[`ondo.${OWNER}`].kind, "venue_credentials");
  assert.match(items[`ondo.${OWNER}`].label, /^Ondo Perps session \(trading wallet\)$/);
  assert.equal(items[`ondo.${DUTY}`].label, "Ondo Perps session (duty wallet)");
  assert.deepEqual(JSON.parse(items[`ondo.${OWNER}`].value), {
    session: { accountId: "42", apiKey: { keyId: "k", secret: "s" }, termsAccepted: true },
    session_sandbox: { token: "sand" },
  });
  assert.deepEqual(v.call("read").reply.session, { accountId: "42", apiKey: { keyId: "k", secret: "s" }, termsAccepted: true });
  assert.deepEqual(v.call("read", { args: ["--env", "sandbox"] }).reply.session, { token: "sand" });
  assert.deepEqual(v.call("read", { owner: DUTY }).reply.session, { token: "duty" });
});

test("what else the item holds is kept, and a bad patch is refused", () => {
  const v = vault();
  writeFileSync(v.file, JSON.stringify({ [`ondo.${OWNER}`]: { label: "kept", kind: "venue_credentials", value: JSON.stringify({ agent_key: { address: "0xabc" } }), updatedAt: "x" } }));
  assert.equal(v.call("set", { input: JSON.stringify({ token: "jwt" }) }).reply.ok, true);
  assert.deepEqual(JSON.parse(v.items()[`ondo.${OWNER}`].value), { agent_key: { address: "0xabc" }, session: { token: "jwt" } });
  assert.equal(v.call("set", { input: JSON.stringify({ secret: "x" }) }).reply.code, "bad_args");
  assert.equal(v.call("set", { input: "not json" }).reply.code, "bad_args");
  assert.equal(v.call("set", { input: JSON.stringify({ token: "x".repeat(5000) }) }).reply.code, "vault_invalid");
  assert.equal(v.call("read", { args: ["--env", "staging"] }).reply.code, "bad_args");
  assert.equal(v.call("read", { owner: "nope" }).reply.code, "bad_args");
});

test("a vault not yet restored reads as no session and still takes a save", () => {
  const v = vault({ DEV_VAULT_PENDING: "1" });
  assert.deepEqual(v.call("read").reply, { ok: true, session: {}, state: "pending" });
  assert.equal(v.call("set", { input: JSON.stringify({ token: "jwt" }) }).reply.ok, true);
  assert.deepEqual(v.call("read").reply.session, { token: "jwt" });
});

test("without the Butler's vault module it says so", () => {
  const res = spawnSync(process.execPath, [SCRIPT, "read", "--owner", OWNER, "--fd", "3"], { env: { PATH: process.env.PATH }, stdio: ["pipe", "pipe", "pipe", "pipe"] });
  assert.equal(JSON.parse(res.output[3].toString()).code, "signer_missing");
});
