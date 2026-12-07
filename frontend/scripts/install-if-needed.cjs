const fs=require('node:fs'),crypto=require('node:crypto'),cp=require('node:child_process');
const key=crypto.createHash('sha256').update(fs.readFileSync('package-lock.json')).update(process.version).digest('hex');
const stamp='node_modules/.aidlc-install-stamp';
if(fs.existsSync(stamp)&&fs.existsSync('node_modules/@angular/cli/package.json')&&fs.readFileSync(stamp,'utf8')===key){console.log('Dependency cache hit');process.exit(0)}
const r=cp.spawnSync(process.platform==='win32'?'npm.cmd':'npm',['ci','--prefer-offline','--no-audit','--no-fund'],{stdio:'inherit',shell:process.platform==='win32'});
if(r.status!==0)process.exit(r.status||1);fs.writeFileSync(stamp,key);
