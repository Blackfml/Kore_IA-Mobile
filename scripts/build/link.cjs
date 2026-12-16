const {join}=require("node:path")
const fs=require("node:fs")
const folder=process.argv[2]
const links=JSON.parse(fs.readFileSync(join(folder,"links.json"),"utf8"))
for(const [from,name,to] of links){
 if(!Number.isInteger(from)||!Number.isInteger(to)||!/^(@[\w.-]+\/)?[\w-][\w.-]*$/.test(name))throw Error(name)
 const root=join(folder,String(from),"node_modules")
 const path=join(root,name)
 fs.mkdirSync(join(path,".."),{recursive:true})
 const target=join(folder,String(to))
 if(!fs.existsSync(path))fs.symlinkSync(target,path,"junction")
 else if(fs.realpathSync(path)!==fs.realpathSync(target))throw Error("Unexpected package destination")
}
