class MachinaHarness < Formula
  desc "Setup launcher for the Machina terminal agent harness"
  homepage "https://github.com/kiazh/Machina-Harness"
  url "https://github.com/kiazh/Machina-Harness/releases/download/v2.5.1/machina-harness-2.5.1.tgz"
  sha256 "75d6ba58c5af6ff757679f7c83e030937f4b718968a325fddeea7d09cf0c080a"
  license "MIT"

  depends_on "node"

  def install
    libexec.install "bin", "package.json", "source.json"
    bin.install_symlink libexec/"bin/machina.cjs" => "machina"
  end

  def caveats
    "Run machina to open Setup and launch the workbench."
  end

  test do
    assert_match "Machina #{version}", shell_output("#{bin}/machina --version")
  end
end
