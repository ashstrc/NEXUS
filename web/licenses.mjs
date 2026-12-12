// Retain the upstream notices from all installed runtime packages in the bundle.
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const lock = JSON.parse(readFileSync("package-lock.json", "utf8"));
const notices = [];
for (const [path, pkg] of Object.entries(lock.packages)) {
  if (!path || pkg.dev || !existsSync(path)) continue;
  const files = readdirSync(path).filter((name) => /^(license|licence|notice|copying)([.-]|$)/i.test(name));
  notices.push(`${path.split("node_modules/").at(-1)} ${pkg.version} (${pkg.license ?? "see upstream notice"})`);
  for (const name of files) notices.push(readFileSync(join(path, name), "utf8").trim());
}
writeFileSync("dist/third-party-notices.txt", notices.join("\n\n") + "\n");
