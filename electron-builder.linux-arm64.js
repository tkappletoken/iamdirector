'use strict';
// Linux arm64 only: package.json's build config with the AppImage toolset that has a static runtime.
// The default toolset's arm64 runtime links to "libz.so" (the zlib1g-dev name), so the AppImage does not start on a
// clean Ubuntu. That toolset also drops the launcher's default --no-sandbox; it is kept here, as on x64.
const { build } = require('./package.json');

module.exports = {
  ...build,
  toolsets: { ...build.toolsets, appimage: '1.0.3' },
  appImage: { ...build.appImage, executableArgs: ['--no-sandbox'] },
};
