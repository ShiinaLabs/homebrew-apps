cask "wifi-lens" do
  version "2.1.1"
  sha256 "44a265347fe0f517ff3cd3236d40510835b7167b0be9d439be864d8bf9c998b4"

  url "https://github.com/SHIINASAMA/wifi-lens/releases/download/v#{version}/WiFiLens.dmg"
  name "WiFi Lens"
  desc "Native Wi-Fi analysis and network diagnostics"
  homepage "https://wifi-lens.shiinalabs.com/"

  livecheck do
    url :url
    strategy :github_latest
  end

  auto_updates true
  depends_on macos: :sonoma

  app "WiFi Lens.app"
end
