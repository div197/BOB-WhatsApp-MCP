# Homebrew Formula Template — builds CGO-free Go bridge + installs Python MCP runtime.
# Note: Homebrew formulas in isolated environments require `resource` blocks for all Python
# PyPI dependencies or `uv`/`pip` installation from your published wheelhouse. Generate
# pinned Python resources with `homebrew-pypi-poet bob-whatsapp-mcp` before submitting to a tap.
class BobWhatsappMcp < Formula
  desc "Universal local-first governed WhatsApp MCP server and pure-Go linked-device bridge"
  homepage "https://github.com/div197/BOB-WhatsApp-MCP"
  url "https://github.com/div197/BOB-WhatsApp-MCP/archive/refs/tags/v0.1.0.tar.gz"
  # sha256 "REPLACE_WITH_SHA256_OF_v0.1.0_TAG_TARBALL"
  license "MIT"

  depends_on "go" => :build
  depends_on "python@3.12"
  depends_on "ffmpeg" => :recommended

  def install
    cd "bridge" do
      ENV["CGO_ENABLED"] = "0"
      system "go", "build", "-trimpath", "-ldflags=-s -w",
             "-o", buildpath/"src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge", "."
    end
    chmod 0755, buildpath/"src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge"

    venv = libexec/"venv"
    system Formula["python@3.12"].opt_bin/"python3.12", "-m", "venv", venv
    system venv/"bin/pip", "install", "--no-cache-dir", buildpath
    bin.install_symlink venv/"bin/bob-whatsapp"
    bin.install_symlink venv/"bin/bob-whatsapp-mcp"
  end

  test do
    assert_match "bob-whatsapp 0.1.0", shell_output("#{bin}/bob-whatsapp --version")
  end
end
