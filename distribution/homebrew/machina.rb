class Machina < Formula
  desc "Setup launcher for the Machina terminal agent harness"
  homepage "https://github.com/kiazh/Machina-Harness"
  url "https://github.com/kiazh/Machina-Harness/releases/download/v2.10.27/machina-harness-2.10.27.tgz"
  sha256 "9b75a1662ef6420a63157b984efc52c9d832384c45279999bfd975621f6ce45a"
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
