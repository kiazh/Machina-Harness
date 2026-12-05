class MachinaHarness < Formula
  desc "Setup launcher for the Machina terminal agent harness"
  homepage "https://github.com/kiazh/Machina-Harness"
  url "https://github.com/kiazh/Machina-Harness/releases/download/v2.5.0/machina-harness-2.5.0.tgz"
  sha256 "66468296a73f78dca1fe19b490120c9ca17f613b2320e33a1c4b7b0c63e59a63"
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
