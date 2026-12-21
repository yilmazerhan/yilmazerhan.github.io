import type { ProbeResult, RuntimeResult } from './monitoring'

// Properties history is ordered newest first. Only promote a compatible patch recorded above the latest base install.
export function displayPackage(result: ProbeResult|null): string {
  if(!result || result.history_status==='unavailable') return '—'
  const history=result.history||[]
  const baseIndex=history.findIndex(e=>e.kind==='package'||(e.kind==='legacy'&&!/(?:^|[-_.])patch/i.test(e.version)))
  if(baseIndex<0) return history.find(e=>e.kind==='patch'||e.kind==='legacy')?.version||result.package?.version||'—'
  const base=history[baseIndex]
  const release=base.version.match(/^\d+\.\d+\.\d+/)?.[0]
  const patch=history.slice(0,baseIndex).find(e=>(e.kind==='patch'||(e.kind==='legacy'&&/patch/i.test(e.version)))&&!!release&&(e.version===release||e.version.startsWith(release+'-')||e.version.startsWith(release+'.')))
  return patch?.version||base.version
}
export function isContainerUp(row:string):boolean {
  const state=row.split('|').slice(1).join('|').trim()
  return /^(up|running)( |$)/i.test(state)&&!/paused|restarting/i.test(state)
}
export function runtimeCounts(info:RuntimeResult){
  if(info.status!=='ok')return null
  if(info.up!=null&&info.down!=null&&info.total!=null)return {up:info.up,down:info.down,partial:false}
  const up=info.containers.filter(isContainerUp).length
  return {up,down:info.containers.length-up,partial:info.containers.length>=30}
}
export function diskSize(kib?:number|null):string {
  return kib==null?'—':`${(kib/1048576).toFixed(1)} GiB`
}
