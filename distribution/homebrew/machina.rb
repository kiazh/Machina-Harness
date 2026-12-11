class Machina < Formula
  desc "Setup launcher for the Machina terminal agent harness"
  homepage "https://github.com/kiazh/Machina-Harness"
  url "https://github.com/kiazh/Machina-Harness/releases/download/v2.8.0/machina-harness-2.8.0.tgz"
  sha256 "0df8d2ba0d56f17d4642cfdf50424ba01c20cac218de48b5b1a7da23c5b81a11"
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
