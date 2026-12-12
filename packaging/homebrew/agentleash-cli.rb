# Version is stamped by tools/release.py. The sha256 below is a placeholder:
# `release.py formula` writes the real one when the release workflow updates the tap.
class AgentleashCli < Formula
  include Language::Python::Virtualenv

  desc "Guardrail that stops AI coding agents shipping bloated or destructive diffs"
  homepage "https://github.com/rkeshri04/agentleash"
  url "https://files.pythonhosted.org/packages/source/a/agentleash-cli/agentleash_cli-1.0.3rc2.tar.gz"
  sha256 "0000000000000000000000000000000000000000000000000000000000000000"
  license "MIT"

  depends_on "python@3.13"

  # No resources: agentleash has no runtime dependencies.
  def install
    virtualenv_install_with_resources
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/agentleash --version")
    assert_match "agentleash", shell_output("#{bin}/agentleash demo")

    # Outside a git repository the CLI must fail with exit code 2, not crash.
    assert_match "git", shell_output("#{bin}/agentleash check 2>&1", 2).downcase
  end
end
