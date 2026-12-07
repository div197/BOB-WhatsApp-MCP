class BobWhatsappMcp < Formula
  include Language::Python::Virtualenv

  desc "Universal local-first governed WhatsApp MCP server and pure-Go linked-device bridge"
  homepage "https://github.com/div197/BOB-WhatsApp-MCP"
  url "https://github.com/div197/BOB-WhatsApp-MCP/archive/refs/tags/v0.1.0.tar.gz"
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

    venv = virtualenv_create(libexec, "python3.12")
    venv.pip_install_and_link buildpath
  end

  test do
    assert_match "bob-whatsapp 0.1.0", shell_output("#{bin}/bob-whatsapp --version")
  end
end
