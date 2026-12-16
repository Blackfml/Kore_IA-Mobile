"""Bundle the compiled pnpm workspace and native Windows Node runtime offline."""
import json, os, shutil, sys, zipfile
from pathlib import Path
root = Path(__file__).resolve().parents[2]
src = Path(sys.argv[1] if len(sys.argv)>1 else root/"build/workflow-source").resolve()
if os.name=="nt":src=Path("\\\\?\\"+str(src))
out = root/"Opencode/opencode-dev/packages/desktop/resources/workflows"
out.mkdir(exist_ok=True)
node=Path(shutil.which("node"))
shutil.copy2(node,out/"node.exe")
queue=[src/"packages/cli"]
ids={queue[0]:0}
links=[]
def dependency(folder,name):
    for parent in (folder,*folder.parents):
        if parent==src.parent:break
        if parent.name=="node_modules":continue
        candidate=parent/"node_modules"/name
        if (candidate/"package.json").is_file():
            real=candidate.resolve()
            if os.name=="nt" and not str(real).startswith("\\\\?\\"):real=Path("\\\\?\\"+str(real))
            return real
with zipfile.ZipFile(out/"engine.zip.tmp","w",compression=zipfile.ZIP_DEFLATED,compresslevel=2) as z:
    for license in src.glob("LICENSE*"):
        if license.is_file():z.write(license,license.name)
    for i,folder in enumerate(queue):
        p=json.loads((folder/"package.json").read_text("utf8"))
        if i==0:assert p["version"]=="3.6.0"
        workspace=folder.is_relative_to(src/"packages")
        deps={**p.get("dependencies",{}),**p.get("optionalDependencies",{}),**p.get("peerDependencies",{})}
        if p["name"]=="n8n-editor-ui":deps={}
        for name in deps:
            path=dependency(folder,name)
            if not path:
                if name in p.get("dependencies",{}) and name not in p.get("optionalDependencies",{}):print("missing",name,p["name"],flush=True)
                continue
            if path not in ids:
                ids[path]=len(queue)
                queue.append(path)
            links.append([i,name,ids[path]])
        for current,dirs,files in os.walk(folder):
            rel=Path(current).relative_to(folder)
            dirs[:]=[d for d in dirs if d not in ("node_modules",".git",".cache",".turbo","__tests__","__mocks__")]
            if workspace and not rel.parts:
                dirs[:]=[d for d in dirs if d in ("dist","templates","bin","static","public","assets","resources","data","locales","lib","build","schemas","vendor","prompts","migrations","files","icons") or d in p.get("files",[])]
            for f in files:
                if f.endswith((".map",".tsbuildinfo",".d.ts",".d.cts",".d.mts",".pdb")) or f.startswith(".env"):continue
                path=Path(current)/f
                if path.is_symlink():continue
                z.write(path,str(i)+"/"+(rel/f).as_posix())
        if i%100==0:print(i,len(queue),z.fp.tell(),flush=True)
    z.writestr("links.json",json.dumps(links))
os.replace(out/"engine.zip.tmp",out/"engine.zip")
print("packed",len(queue),len(links))
