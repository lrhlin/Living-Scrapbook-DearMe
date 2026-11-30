const fs = require('node:fs');
const path = require('node:path');
const { Resvg } = require('@resvg/resvg-js');

const svg = fs.readFileSync(process.argv[2], 'utf8');
const fonts = path.join(__dirname, '../backend/app/static/fonts');
const renderer = new Resvg(svg, {
  fitTo: { mode: 'width', value: 1024 },
  font: { loadSystemFonts: false, fontFiles: [
    path.join(fonts, 'Caveat-Regular.ttf'), path.join(fonts, 'LXGWWenKai-Regular.ttf')
  ], defaultFontFamily: 'Caveat' }
});
if (process.argv[4] === '--outline-text') fs.writeFileSync(process.argv[2], renderer.toString());
fs.writeFileSync(process.argv[3], renderer.render().asPng());
