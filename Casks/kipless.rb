cask "kipless" do
  version "1.3.0"
  sha256 "d15bbb81390e9f57027fddbdec5716a91c490c007efb9537d2f58ca824f7e310"

  url "https://github.com/ShiinaLabs/Kipless/releases/download/v#{version}/Kipless.dmg"
  name "Kipless"
  desc "Lightweight utility for controlling system and display sleep"
  homepage "https://github.com/ShiinaLabs/Kipless"

  # Kipless updates itself through Sparkle. Without this Homebrew would keep
  # offering its own upgrade of an app that has already moved on, so the Cask
  # installs and the app updates — the same arrangement WiFi Lens uses here.
  auto_updates true
  depends_on macos: :sonoma

  app "Kipless.app"
end
