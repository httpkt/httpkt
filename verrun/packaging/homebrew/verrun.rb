# Formula for the tap OWNER/homebrew-tap (brew install OWNER/tap/verrun). Not published yet.
# At each release: set url to the sdist of that version and sha256 to its checksum (docs/RELEASING.md).
class Verrun < Formula
  include Language::Python::Virtualenv

  desc "Local-first AI software engineering orchestration with human governance"
  homepage "https://github.com/OWNER/verrun"
  url "https://files.pythonhosted.org/packages/source/v/verrun/verrun-0.1.0.tar.gz"
  sha256 "REPLACE_WITH_THE_SDIST_SHA256"
  license "Apache-2.0"

  depends_on "python@3.13"

  def install
    virtualenv_install_with_resources # no resources: Verrun uses the standard library only
  end

  test do
    assert_match "verrun #{version}", shell_output("#{bin}/verrun --version")
    assert_match "usage: verrun COMMAND", shell_output("#{bin}/verrun --help")
  end
end
