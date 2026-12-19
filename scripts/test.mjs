import { spawnSync } from "node:child_process";

function run(program, args) {
  const result = spawnSync(program, args, { stdio: "inherit" });
  if (result.error) {
    console.error(result.error.message);
    process.exit(1);
  }
  if (result.status !== 0) process.exit(result.status ?? 1);
}

const composeArgs = ["docker", "compose", "run", "--build", "--rm", "tests"];
const wsl = process.env.DENTCOURSE_DOCKER_WSL;
if (wsl) run("wsl", ["-d", wsl, "--cd", process.cwd(), "--", ...composeArgs]);
else run(composeArgs[0], composeArgs.slice(1));
run(process.execPath, ["--test", "tests/pilot.test.mjs"]);
