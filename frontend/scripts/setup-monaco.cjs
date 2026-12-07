const fs = require('node:fs');
const path = require('node:path');

const loader = path.resolve(__dirname, '../node_modules/monaco-editor/min/vs/loader.js');
if (!fs.existsSync(loader)) {
  console.error('Install frontend dependencies with npm ci to enable Monaco.');
  process.exitCode = 1;
} else {
  console.log('The Angular build already includes the pinned Monaco assets.');
}
