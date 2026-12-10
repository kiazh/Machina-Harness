class Machina < Formula
  desc "Setup launcher for the Machina terminal agent harness"
  homepage "https://github.com/kiazh/Machina-Harness"
  url "https://github.com/kiazh/Machina-Harness/releases/download/v2.5.2/machina-harness-2.5.2.tgz"
  sha256 "db079a188fa20d016731809c1ed698ae33bbbdf73442ee5f2ac7ff4be14d7b79"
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
