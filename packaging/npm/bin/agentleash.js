#!/usr/bin/env node
"use strict";

// Thin launcher: finds a way to run the Python CLI and passes everything
// (arguments, stdio, environment, exit code) through unchanged.
//
// Order: uvx, then pipx, then the Python source bundled in this package.
// AGENTLEASH_RUNNER=uvx|pipx|python forces one of them.

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const { version } = require("../package.json");

const PACKAGE = "agentleash-cli";
const MIN_PYTHON = [3, 10];
const EXIT_ERROR = 2;
const INSTALL_HINT = [
  "Install uv (https://docs.astral.sh/uv/) and run again, install Python (https://www.python.org/downloads/),",
  `or pip install ${PACKAGE}.`,
].join(" ");
const IS_WINDOWS = process.platform === "win32";

// pip normalizes "1.2.0-rc.1" to 1.2.0rc1, so the npm version works as a pin.
const SPEC = `${PACKAGE}==${version}`;

function fail(message) {
  process.stderr.write(`agentleash: ${message}\n`);
  return EXIT_ERROR;
}

function which(name, env = process.env) {
  const exts = IS_WINDOWS ? (env.PATHEXT || ".EXE;.CMD").split(";") : [""];
  for (const dir of (env.PATH || "").split(path.delimiter)) {
    if (!dir) continue;
    for (const ext of exts) {
      const candidate = path.join(dir, name + ext);
      try {
        if (fs.statSync(candidate).isFile()) {
          if (!IS_WINDOWS) fs.accessSync(candidate, fs.constants.X_OK);
          return candidate;
        }
      } catch {
        // not here, keep looking
      }
    }
  }
  return null;
}

// One interpreter start does both the version check and the run, which keeps
// the wrapper close to a bare `python -m agentleash`.
function pythonProgram(minimum = MIN_PYTHON) {
  const need = minimum.join(".");
  const message = `agentleash: Python ${need}+ is required (found %s). ${INSTALL_HINT}`;
  // A single line: multi-line -c arguments are fragile through Windows quoting.
  const guard = `sys.version_info < (${minimum.join(", ")}) and (sys.stderr.write(${JSON.stringify(message)} % sys.version.split()[0] + "\\n"), sys.exit(${EXIT_ERROR}))`;
  return `import sys; ${guard}; from agentleash.cli import main; sys.exit(main())`;
}

function findPython() {
  const candidates = IS_WINDOWS
    ? [["py", "-3"], ["python"], ["python3"]]
    : [["python3"], ["python"]];
  for (const [name, ...prefix] of candidates) {
    const exe = which(name);
    if (exe) return [exe, ...prefix];
  }
  return null;
}

function bundledSource() {
  const dir = path.join(__dirname, "..", "python");
  return fs.existsSync(path.join(dir, "agentleash", "__main__.py")) ? dir : null;
}

// Returns {command: [exe, ...args], env} or {error: message}.
function resolveRunner(args, preference = process.env.AGENTLEASH_RUNNER) {
  const known = ["uvx", "pipx", "python"];
  if (preference && !known.includes(preference)) {
    return { error: `AGENTLEASH_RUNNER must be one of ${known.join(", ")}, got "${preference}"` };
  }
  const order = preference ? [preference] : known;

  for (const runner of order) {
    if (runner === "uvx") {
      const uvx = which("uvx");
      if (uvx) return { command: [uvx, "--from", SPEC, "agentleash", ...args] };
    } else if (runner === "pipx") {
      const pipx = which("pipx");
      if (pipx) return { command: [pipx, "run", "--spec", SPEC, "agentleash", ...args] };
    } else {
      const source = bundledSource();
      if (!source) return { error: "this package has no bundled Python source; install uv or pipx, or pip install " + PACKAGE };
      const python = findPython();
      if (!python) return { error: `Python ${MIN_PYTHON.join(".")}+ was not found on PATH. ${INSTALL_HINT}` };
      const existing = process.env.PYTHONPATH;
      return {
        command: [...python, "-c", pythonProgram(), ...args],
        env: { ...process.env, PYTHONPATH: existing ? source + path.delimiter + existing : source },
      };
    }
  }
  return { error: `${preference} was requested but is not installed` };
}

function main(args) {
  const runner = resolveRunner(args);
  if (runner.error) return fail(runner.error);

  const [exe, ...rest] = runner.command;
  const result = spawnSync(exe, rest, { stdio: "inherit", env: runner.env || process.env });
  if (result.error) return fail(`could not run ${exe}: ${result.error.message}`);
  if (result.signal) return 128 + (os.constants.signals[result.signal] || 0);
  return result.status;
}

if (require.main === module) {
  process.exitCode = main(process.argv.slice(2));
}

module.exports = { resolveRunner, which, findPython, pythonProgram };
