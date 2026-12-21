import { useState, useRef, useEffect, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, RefreshCw, Server as ServerIcon, AlertTriangle, Plus, Trash2, X, Pencil, Container } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { isAxiosError } from 'axios'
import { useMyEffectivePermissions } from '@/api/users'
import { displayPackage, runtimeCounts, isContainerUp, diskSize } from '@/api/monitoringDisplay'
import { monitoringApi, Server, TargetSettings, HistoryEntry, Sample, ProbeResult, RuntimeResult } from '@/api/monitoring'

const panel = 'rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 p-4'
const field = 'mt-1 w-full rounded-lg border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-gray-500 dark:placeholder:text-gray-400 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500'
const button = 'inline-flex items-center justify-center gap-2 rounded-lg border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 text-gray-800 dark:text-gray-100 px-3 py-2 text-sm font-medium hover:bg-gray-100 dark:hover:bg-gray-700 disabled:opacity-50 disabled:cursor-not-allowed focus-visible:ring-2 focus-visible:ring-blue-500'
const primary = 'inline-flex items-center justify-center gap-2 rounded-lg bg-blue-700 dark:bg-blue-300 text-white dark:text-gray-950 px-3 py-2 text-sm font-semibold hover:bg-blue-800 dark:hover:bg-blue-200 disabled:opacity-50 disabled:cursor-not-allowed focus-visible:ring-2 focus-visible:ring-blue-500'

function Modal({title,subtitle,onClose,children,busy=false,wide=false,tr,actions}:{title:string;subtitle?:string;onClose:()=>void;children:ReactNode;busy?:boolean;wide?:boolean;tr:boolean;actions?:ReactNode}) {
  const ref=useRef<HTMLDialogElement>(null)
  useEffect(()=>{const dialog=ref.current; if(!dialog)return; dialog.showModal(); return ()=>{if(dialog.open)dialog.close()}},[])
  return <dialog ref={ref} aria-label={title} onCancel={e=>{e.preventDefault();if(!busy)onClose()}} className={`m-auto w-[calc(100%_-_2rem)] ${wide?'max-w-5xl':'max-w-2xl'} max-h-[90dvh] overflow-hidden rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-100 shadow-2xl p-0 backdrop:bg-gray-950/60`}>
    <div className="flex flex-col max-h-[90dvh]">
      <header className="flex items-start justify-between gap-3 border-b border-gray-200 dark:border-gray-700 px-5 py-4 shrink-0"><div className="min-w-0"><h2 className="text-lg font-semibold break-words">{title}</h2>{subtitle&&<p className="mt-1 text-sm text-gray-500 dark:text-gray-400 break-words">{subtitle}</p>}</div><div className="flex items-center gap-2">{actions}<button type="button" className={button} onClick={onClose} disabled={busy} aria-label={tr?'Kapat':'Close'}><X className="w-4 h-4"/></button></div></header>
      <div className="min-h-0 overflow-y-auto overscroll-contain p-5 space-y-4">{children}</div>
    </div>
  </dialog>
}
function ContainerList({result:r,tr}:{result:ProbeResult|null;tr:boolean}) {
  const l=(a:string,b:string)=>tr?a:b
  const [filter,setFilter]=useState('all')
  const old:RuntimeResult|undefined=r?.docker_status?{status:r.docker_status,containers:r.containers||[]}:undefined
  const runtimes:Partial<Record<'docker'|'podman',RuntimeResult>>=r?.runtimes??(old?{docker:old}:{})
  return <div className="space-y-4"><div className="flex gap-2">{[['all',l('Tümü','All')],['up','Up'],['down','Down']].map(([key,label])=><button key={key} className={filter===key?primary:button} onClick={()=>setFilter(key)}>{label}</button>)}</div><p className="text-sm text-gray-500 dark:text-gray-400">{l('Docker ve Podman ayrı ayrı sorgulanır. Yalnızca SSH kullanıcısının erişebildiği container’lar gösterilir.','Docker and Podman are queried separately. Only containers accessible to the SSH user are shown.')}</p>{(['docker','podman'] as const).map(engine=>{const info=runtimes[engine];return <section className={panel} key={engine}><h3 className="flex items-center gap-2 font-semibold mb-3"><Container className="w-4 h-4"/>{engine==='docker'?'Docker':'Podman'}{info?.status==='ok'&&<RuntimeCount info={info}/>}</h3>{!info?<p className="text-sm text-gray-500 dark:text-gray-400">{l('Henüz ölçülmedi. Sunucuyu kontrol et.','Not measured yet. Check server.')}</p>:info.status==='alias'?<p className="block text-sm">{l('Podman uyumluluk komutu; sonuçlar Podman bölümünde.','Podman compatibility command; see Podman section.')}</p>:info.status==='not_installed'?<p className="text-sm text-gray-500 dark:text-gray-400">{l('Kurulu değil veya PATH üzerinde değil.','Not installed or not on PATH.')}</p>:info.status==='unavailable'?<p className="text-sm text-amber-700 dark:text-amber-300">{l('Sorgulanamadı: yetki, servis veya zaman aşımı.','Unavailable: permissions, service or timeout.')}</p>:!info.containers.length?<p className="block text-sm">{l('Container yok.','No containers.')}</p>:<div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr className="text-left text-gray-500 dark:text-gray-400"><th className="p-2">{l('Container adı','Container name')}</th><th className="p-2">{l('Durum','Status')}</th></tr></thead><tbody>{info.containers.filter(line=>filter==='all'||(filter==='up')===isContainerUp(line)).map((line,i)=>{const [name,...rest]=line.split('|');const state=rest.join('|');return <tr className="border-t border-gray-200 dark:border-gray-700" key={i}><td className="p-2 break-all">{name}</td><td className={`p-2 ${isContainerUp(line)?'text-emerald-700 dark:text-emerald-400':'text-red-600 dark:text-red-400'}`}>{isContainerUp(line)?'UP':'DOWN'} · {state}</td></tr>})}</tbody></table><p className="text-xs text-gray-500 dark:text-gray-400 mt-2">{l('Her durum için en fazla 30 isim gösterilir; sayaçlar tüm erişilebilir container’ları kapsar.','Up to 30 names per state; counters cover all accessible containers.')}</p></div>}</section>})}</div>
}
function RuntimeCount({info}:{info:RuntimeResult}) {
  const counts=runtimeCounts(info)
  if(!counts)return <span className="text-xs text-gray-500 dark:text-gray-400">—</span>
  return <span className="inline-flex gap-2 text-xs font-medium"><span className="text-emerald-700 dark:text-emerald-400">{counts.up}{counts.partial?'+':''} Up</span><span className={counts.down?'text-red-600 dark:text-red-400':'text-gray-500 dark:text-gray-400'}>{counts.down}{counts.partial?'+':''} Down</span></span>
}
function RuntimeSummary({result:r,tr}:{result:ProbeResult|null;tr:boolean}) {
  const old:RuntimeResult|undefined=r?.docker_status?{status:r.docker_status,containers:r.containers||[]}:undefined
  const runtimes:Partial<Record<'docker'|'podman',RuntimeResult>>=r?.runtimes??(old?{docker:old}:{})
  const engines=(['docker','podman'] as const).filter(e=>runtimes[e]&&runtimes[e]?.status!=='alias'&&runtimes[e]?.status!=='not_installed')
  if(!engines.length)return <span className="text-xs text-gray-500 dark:text-gray-400">{runtimes.docker?.status==='not_installed'&&runtimes.podman?.status==='not_installed'?(tr?'Runtime yok':'No runtime'):'—'}</span>
  return <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs">{engines.map(engine=><span className="inline-flex items-center gap-2" key={engine}><span className="font-medium">{engine==='docker'?'Docker':'Podman'}</span>{runtimes[engine]?.status==='ok'?<RuntimeCount info={runtimes[engine]!}/>:<span className="text-amber-700 dark:text-amber-300">{tr?'Sorgulanamadı':'Unavailable'}</span>}</span>)}</div>
}
function Notes({server:s,tr,canEdit}:{server:Server;tr:boolean;canEdit:boolean}) {
  const qc=useQueryClient(); const [editing,setEditing]=useState(false); const [draft,setDraft]=useState(s.notes||''); const [busy,setBusy]=useState(false);const [error,setError]=useState('');
  const l=(a:string,b:string)=>tr?a:b
  async function save(){setBusy(true);setError('');try{const updated=await monitoringApi.saveNotes(s.id,draft);qc.setQueryData<Server[]>(['monitoring-servers'],old=>old?.map(v=>v.id===s.id?updated:v));setEditing(false);await qc.invalidateQueries({queryKey:['monitoring-servers']})}catch(e){setError(describeError(e,l('Not kaydedilemedi.','Could not save note.')))}finally{setBusy(false)}}
  return <section className="space-y-3"><div className="flex items-center justify-between"><h3 className="font-semibold">{l('Sunucu notları','Server notes')}</h3>{!editing&&canEdit&&<button className={button} onClick={()=>{setDraft(s.notes||'');setEditing(true);setError('')}}><Pencil className="w-4 h-4"/>{l('Düzenle','Edit')}</button>}</div>{editing?<><textarea aria-label={l('Sunucu notu','Server note')} className={field} rows={5} maxLength={2000} disabled={busy} value={draft} onChange={e=>setDraft(e.target.value)}/><div className="flex justify-end gap-2"><button className={button} disabled={busy} onClick={()=>{setEditing(false);setError('')}}>{l('İptal','Cancel')}</button><button className={primary} disabled={busy} onClick={()=>void save()}>{l('Kaydet','Save')}</button></div></>:<p className="whitespace-pre-wrap break-words rounded-lg border border-gray-200 dark:border-gray-700 p-3 text-sm">{s.notes||l('Henüz not eklenmedi.','No notes yet.')}</p>}{error&&<p role="alert" className="text-sm text-red-600 dark:text-red-400">{error}</p>}</section>
}
function describeError(err: unknown, fallback: string) {
  if (isAxiosError(err) && typeof err.response?.data?.detail === 'string') return err.response.data.detail
  return fallback
}
function date(value: string | null, locale: string) {
  return value ? new Date(value).toLocaleString(locale) : '—'
}
function Metric({ value }: {value?: number | null}) {
  if (value == null) return <span>—</span>
  return <div className="min-w-0"><span className={value >= 85 ? 'text-red-600 dark:text-red-400 font-semibold' : ''}>{value}%</span><div className="h-1 rounded bg-gray-200 dark:bg-gray-700 mt-1"><div className={`h-1 rounded ${value >= 85 ? 'bg-red-500' : value >= 70 ? 'bg-amber-500' : 'bg-emerald-500'}`} style={{width: `${value}%`}} /></div></div>
}
function History({ entries, tr }: {entries: HistoryEntry[]; tr: boolean}) {
  return entries.length ? <div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr className="text-left text-gray-500 dark:text-gray-400"><th className="p-2">{tr ? 'Tür' : 'Type'}</th><th className="p-2">{tr ? 'Versiyon' : 'Version'}</th><th className="p-2">{tr ? 'Kurulum tarihi (sunucu saati)' : 'Installed at (server time)'}</th></tr></thead><tbody>{entries.map((entry,i)=><tr key={i} className="border-t dark:border-gray-700"><td className="p-2">{entry.kind}</td><td className="p-2 font-mono break-all">{entry.version}</td><td className="p-2">{entry.installed_at || '—'}</td></tr>)}</tbody></table></div> : <p className="text-sm text-gray-500 dark:text-gray-400">{tr ? 'Tanınan paket/patch satırı yok.' : 'No recognized package/patch entries.'}</p>
}
function sshError(code:string,tr:boolean) {
  const messages:Record<string,[string,string]>={
    authentication:['Kullanıcı adı veya şifre kabul edilmedi.','Username or password rejected.'],
    network:['Sunucuya erişilemiyor. VPN, IP ve portu kontrol et.','Cannot reach server. Check VPN, host and port.'],
    timeout:['SSH bağlantısı veya komut zaman aşımına uğradı.','SSH connection or command timed out.'],
    host_key_mismatch:['Sunucu kimliği eşleşmiyor. Güvenilir kaynaktan doğrula.','Host identity mismatch. Verify independently.'],
    ssh_negotiation:['SSH algoritmaları uyuşmuyor. Sunucu SSH ayarlarını kontrol et.','SSH algorithms do not match. Check server SSH configuration.'],
    ssh_disconnected:['SSH sunucusu bağlantıyı kapattı.','SSH server closed the connection.'],
    remote_command_denied:['Sunucu uzaktan komut çalıştırmaya izin vermedi.','Remote command execution denied.'],
    remote_command_failed:['SSH komutu başarısız oldu.','SSH command failed.'],
    ssh_transport:['SSH oturumu kurulamadı; sunucu günlüklerini kontrol et.','SSH session failed; check server logs.'],
    local_ssh_error:['Backend SSH aracı çalıştırılamadı.','Backend SSH tool failed.'],
    address_not_allowed:['Bu adres izlenemez (loopback veya link-local).','This address cannot be monitored (loopback or link-local).'],
    credentials_missing:['Şifre eksik.','Missing password.'],credential_decryption:['Kayıtlı şifre çözülemedi.','Stored password could not be decrypted.'],
    configuration:['Bağlantı ayarları geçersiz.','Invalid connection configuration.'],unexpected_response:['Sunucu ölçüm komutuna beklenen yanıtı vermedi.','Unexpected monitoring command response.'],internal_probe_error:['Monitoring kontrolünde iç hata.','Internal monitoring error.'],ssh_failed:['Önceki sürümden SSH hatası; tekrar kontrol et.','Legacy SSH error; retry check.']}
  return messages[code]?.[tr?0:1] || (tr?'Kontrol hatası: ':'Check failed: ')+code
}
function snapshot(s:Server):ProbeResult|null {return s.result?.status==='online'?s.result:s.result?.last_success||null}
function Trend({samples,tr}:{samples:Sample[];tr:boolean}) {
  const data=samples.slice(0,96).reverse()
  const series=[{k:'cpu' as const,c:'#2563eb',n:'CPU'},{k:'ram' as const,c:'#16a34a',n:'RAM'},{k:'disk' as const,c:'#d97706',n:'Disk'}]
  const x=(i:number)=>40+i*540/Math.max(1,data.length-1)
  const y=(v:number)=>130-1.1*v
  if(!data.some(d=>series.some(s=>d[s.k]!=null))) return <p className="text-sm text-gray-500 dark:text-gray-400">{tr?'Henüz ölçüm yok.':'No samples yet.'}</p>
  return <div className="space-y-2"><div className="flex gap-4 text-xs">{series.map(s=><span key={s.k} style={{color:s.c}}>● {s.n}</span>)}</div><svg viewBox="0 0 600 150" className="w-full max-h-64" role="img" aria-label={tr?'Son ölçümlerin kaynak kullanım grafiği':'Recent resource samples chart'}>{[0,25,50,75,100].map(v=><g key={v}><line x1="40" x2="580" y1={y(v)} y2={y(v)} stroke="currentColor" opacity="0.13"/><text x="4" y={y(v)+4} fontSize="10" fill="currentColor">{v}%</text></g>)}{series.map(s=><g key={s.k}>{data.map((d,i)=>{const v=d[s.k], prev=data[i-1]?.[s.k];if(v==null)return null;return <g key={i}>{prev!=null&&<line x1={x(i-1)} y1={y(prev)} x2={x(i)} y2={y(v)} stroke={s.c} strokeWidth="1.8"/>}<circle cx={x(i)} cy={y(v)} r="2" fill={s.c}><title>{date(d.at,tr?'tr-TR':'en-US')} · {s.n}: {v}%</title></circle></g>})}</g>)}</svg><div className="flex justify-between text-xs text-gray-500 dark:text-gray-400"><span>{date(data[0].at,tr?'tr-TR':'en-US')}</span><span>{date(data[data.length-1].at,tr?'tr-TR':'en-US')}</span></div><p className="text-xs text-gray-500 dark:text-gray-400">{tr?'Son 96 ölçüm, ölçüm sırasına göre; boşluklar eksik ölçümlerdir.':'Last 96 samples in observation order; gaps indicate missing data.'}</p></div>
}
function Detail({server:s,tr,onClose,onEdit,onRemove,onCheck,checking,canEdit,canDelete}:{server:Server;tr:boolean;onClose:()=>void;onEdit:()=>void;onRemove:()=>void;onCheck:()=>void;checking:boolean;canEdit:boolean;canDelete:boolean}) {
  const [tab,setTab]=useState('overview'); const l=(a:string,b:string)=>tr?a:b; const r=snapshot(s)
  const tabs=[['overview',l('Genel Bakış','Overview')],['packages',l('Paket & Patch','Packages & patches')],['processes','Process'],['docker',l('Container’lar','Containers')],['history',l('Geçmiş','History')],['notes',l('Notlar','Notes')],['settings',l('Ayarlar','Settings')]]
  const changes=s.changes||[]; const samples=s.samples||[]
  return <Modal title={s.name} subtitle={`${s.host} · ${s.username}`} onClose={onClose} tr={tr} wide actions={canEdit&&<button className={button} disabled={checking||!s.configured} onClick={onCheck}><RefreshCw className={`w-4 h-4 ${checking?'animate-spin':''}`}/>{l('Şimdi ölç','Check now')}</button>}>
  {s.result?.status!=='online' && r&&<p className="text-amber-700 dark:text-amber-300 text-sm">{l('Güncel değil — son başarılı ölçüm','Stale — last successful sample')}: {date(s.result?.last_success_at||null,tr?'tr-TR':'en-US')}</p>}
  {s.result?.error&&<p className="text-red-600 dark:text-red-400 text-sm">{sshError(s.result.error,tr)}</p>}
  <div className="flex flex-wrap gap-2 border-b border-gray-200 dark:border-gray-700 pb-3">{tabs.map(([key,label])=><button key={key} className={tab===key?primary:button} onClick={()=>setTab(key)}>{label}</button>)}</div>
  {tab==='overview'&&<><div className="grid grid-cols-2 gap-3">{([['CPU',r?.cpu],['RAM',r?.ram],['Disk',r?.disk],['Swap',r?.swap]] as [string,number|null|undefined][]).map(([n,v])=><div className={panel} key={n}><p className="text-sm text-gray-500 dark:text-gray-400">{n}</p><Metric value={v}/></div>)}</div><dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">{[['Hostname',r?.hostname],['OS',r?.os],['Kernel',r?.kernel],['Uptime',r?.uptime==null?'—':`${Math.floor(r.uptime/86400)}d ${Math.floor(r.uptime%86400/3600)}h`],[l('CPU çekirdek','CPU cores'),r?.cores],[l('Toplam RAM','Total RAM'),r?.memory_kib==null?'—':`${(r.memory_kib/1048576).toFixed(1)} GiB`],[l('Disk toplam (/)','Disk total (/)'),diskSize(r?.disk_total_kib)],[l('Disk kullanılan (/)','Disk used (/)'),diskSize(r?.disk_used_kib)],[l('Disk kullanılabilir (/)','Disk available (/)'),diskSize(r?.disk_available_kib)],[l('Ana paket','Base package'),r?.package?.version],[l('Son kayıtlı patch','Latest recorded patch'),r?.patch?.version],[l('Son kontrol','Last check'),date(s.checked_at,tr?'tr-TR':'en-US')],[l('Son başarılı kontrol','Last successful check'),date(s.result?.last_success_at||null,tr?'tr-TR':'en-US')]].map(([k,v])=><div key={k} className="rounded-lg bg-gray-50 dark:bg-gray-800/70 p-3"><dt className="text-gray-500 dark:text-gray-400">{k}</dt><dd className="font-medium break-words">{v??'—'}</dd></div>)}</dl></>}
  {tab==='packages'&&<><p className="font-mono text-xs break-all text-gray-500 dark:text-gray-400">{s.file_path}</p>{r?.history_status==='unavailable'&&<p className="text-amber-700 dark:text-amber-300 text-sm">{l('Dosya okunamadı.','File unavailable.')}</p>}<History entries={r?.history||[]} tr={tr}/><h3 className="font-semibold">{l('Paket değişiklik geçmişi','Package change history')}</h3>{changes.map(change=><details key={change.observed_at} className="border-t dark:border-gray-700 py-2"><summary className="cursor-pointer text-sm">{date(change.observed_at,tr?'tr-TR':'en-US')} · {change.history.length} {l('kayıt','entries')}</summary><History entries={change.history} tr={tr}/></details>)}</>}
  {tab==='processes'&&<><p className="text-sm text-gray-500 dark:text-gray-400">{l('CPU sıralı süreçler: PID, komut, CPU%, RAM%, RSS (KiB). ps değerleri süreç ömrü ortalamasıdır.','CPU-ranked processes: PID, command, CPU%, RAM%, RSS (KiB). ps CPU is lifetime average.')}</p><pre className="text-xs overflow-x-auto whitespace-pre rounded-lg bg-gray-50 dark:bg-gray-800 p-3">{r?.processes?.join('\n')||'—'}</pre></>}
  {tab==='docker'&&<ContainerList result={r} tr={tr}/>}
  {tab==='history'&&<><Trend samples={samples} tr={tr}/><h3 className="font-semibold">{l('Olay ve kontrol geçmişi','Event and check history')}</h3><div className="space-y-2">{[...samples.slice(0,50).map(v=>({at:v.at,label:v.status==='online'?((v.cpu??0)>=85||(v.ram??0)>=90||(v.disk??0)>=85?l('Yüksek kaynak kullanımı','High resource usage'):l('SSH kontrolü başarılı','SSH check successful')):sshError(v.error||v.status,tr)})),...changes.map(v=>({at:v.observed_at,label:l('Paket geçmişi kaydı alındı/değişti','Package history recorded/changed')}))].sort((a,b)=>b.at.localeCompare(a.at)).map((v,i)=><div key={i} className="border-b dark:border-gray-700 pb-2 text-sm">{v.label}<p className="text-xs text-gray-500 dark:text-gray-400">{date(v.at,tr?'tr-TR':'en-US')}</p></div>)}</div></>}
  {tab==='notes'&&<Notes server={s} tr={tr} canEdit={canEdit}/>}
  {tab==='settings'&&<><p className="block text-sm">{l('Sahibi','Owner')}: {s.owner||'—'} · {l('Grup','Group')}: {s.group_name||'—'}</p><p className="block text-sm">{l('Kontrol sıklığı','Interval')}: {s.interval_minutes} min · {s.enabled?l('Otomatik açık','Auto on'):l('Otomatik kapalı','Auto off')}</p><div className="flex gap-2">{canEdit&&<button className={primary} onClick={onEdit}>{l('Düzenle','Edit')}</button>}{canDelete&&<button className={`${button} text-red-600 dark:text-red-400`} disabled={checking} onClick={onRemove}>{l('Sunucuyu sil','Delete server')}</button>}</div></>}
  </Modal>
}
function Editor({ server, onClose, onNotice, tr }: {server: Server | null; onClose: () => void; onNotice: (message:string) => void; tr: boolean}) {
  const qc = useQueryClient()
  const [name,setName] = useState(server?.name || '')
  const [owner,setOwner] = useState(server?.owner || '')
  const [group,setGroup] = useState(server?.group_name || '')
  const [host,setHost] = useState(server?.host || '')
  const [port,setPort] = useState(server?.port.toString() || '22')
  const [username,setUsername] = useState(server?.username || 'pamuser')
  const [password,setPassword] = useState('')
  const [hostKey,setHostKey] = useState(server?.host_key || '')
  const [candidate,setCandidate] = useState<{host_key:string;fingerprint:string;algorithm:string}|null>(null)
  const [path,setPath] = useState(server?.file_path || '/pam/gui/netright/netright.properties')
  const [enabled,setEnabled] = useState(server?.enabled ?? true)
  const [interval,setInterval] = useState(server?.interval_minutes || 5)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const [tested,setTested] = useState(false)
  const l = (a:string,b:string) => tr ? a : b
  const sameIdentity = !!server && host.trim()===server.host && Number(port)===server.port && username.trim()===server.username && hostKey===server.host_key
  const hasPassword = !!password || (sameIdentity && !!server?.has_password)
  const resetTest = () => {setTested(false);setError('')}
  const resetHost = () => {resetTest();setHostKey('');setCandidate(null)}
  const connection = {host:host.trim(),port:Number(port),username:username.trim(),password:password || null,host_key:hostKey,file_path:path.trim()}
  async function test(approvedKey?:string) {
    setBusy(true); resetTest()
    try {
      if (!host.trim() || !username.trim() || !Number.isInteger(Number(port)) || Number(port)<1 || Number(port)>65535) throw new Error(l('IP, kullanıcı adı ve portu kontrol et.','Check host, username and port.'))
      const key = approvedKey || hostKey
      if (!password && !hasPassword) throw new Error(l('SSH şifresini gir.','Enter the SSH password.'))
      if (!key) {setCandidate(await monitoringApi.discover(host.trim(),Number(port)));return}
      const result = await monitoringApi.test({...connection,host_key:key,server_id:server?.id})
      if (result.status==='online') {setTested(true); if (!name.trim() && result.hostname) setName(result.hostname)}
      else setError(sshError(result.error||result.status,tr)+(result.exit_code==null?'':` (SSH exit ${result.exit_code})`))
    } catch(err) {setError(describeError(err,err instanceof Error?err.message:l('Bağlantı kurulamadı.','Connection failed.')))}
    finally {setBusy(false)}
  }
  async function save(e: React.FormEvent) {
    e.preventDefault();setBusy(true);setError('')
    const body:TargetSettings={...connection,name:name.trim()||host.trim(),owner,group_name:group,clear_password:false,enabled,interval_minutes:interval}
    try {
      if (!tested && !(sameIdentity && !password && server?.configured && path.trim()===server.file_path)) throw new Error(l('Önce bağlantıyı test et.','Test the connection first.'))
      const saved=server?await monitoringApi.save(server.id,body):await monitoringApi.create(body)
      if(tested) {
        try {await monitoringApi.check(saved.id)}
        catch {onNotice(l('Sunucu kaydedildi. İlk ölçüm alınamadı; listeden tekrar kontrol edebilirsin.','Server saved. Initial measurement failed; retry from the list.'))}
      }
      setPassword('');await qc.invalidateQueries({queryKey:['monitoring-servers']});onClose()
    } catch(err) {setError(describeError(err,err instanceof Error?err.message:l('Ayarlar kaydedilemedi.','Could not save settings.')));await qc.invalidateQueries({queryKey:['monitoring-servers']})}
    finally {setBusy(false)}
  }
  return <Modal title={server?l('Sunucu düzenle','Edit server'):l('Yeni sunucu ekle','Add server')} subtitle={server?`${server.name} · ${server.host}`:undefined} tr={tr} onClose={onClose} busy={busy}><form onSubmit={save} className="space-y-4">
    <p className="text-sm text-gray-500 dark:text-gray-400">{l('IP ve SSH şifreni gir, bağlantıyı test et. Diğer ayarlar isteğe bağlıdır.','Enter IP and SSH password, then test. Other settings are optional.')}</p>
    <fieldset disabled={busy} className="space-y-4 disabled:opacity-70">
      <div className="grid gap-3 md:grid-cols-2">
        <label className="block text-sm">{l('IP / Host','IP / Host')}<input className={field} required value={host} onChange={e=>{setHost(e.target.value);resetHost()}} placeholder="10.20.x.x" maxLength={255}/></label>
        <label className="block text-sm">{l('Sunucu adı (isteğe bağlı)','Server name (optional)')}<input className={field} value={name} onChange={e=>setName(e.target.value)} placeholder={l('Boş bırak = hostname otomatik','Blank = automatic hostname')} maxLength={255}/></label>
        <label className="block text-sm">{l('Kullanıcı adı','Username')}<input className={field} required value={username} onChange={e=>{setUsername(e.target.value);resetTest()}} maxLength={255}/></label>
        <label className="block text-sm">{l('SSH şifresi','SSH password')}<input type="password" autoComplete="new-password" className={field} value={password} onChange={e=>{setPassword(e.target.value);resetTest()}} placeholder={sameIdentity&&server?.has_password?l('Kayıtlı şifreyi koru','Keep saved password'):l('pamuser şifresi','pamuser password')} maxLength={512}/></label>
      </div>
        <label className="block text-sm">{l('Sahibi','Owner')}<input className={field} value={owner} onChange={e=>setOwner(e.target.value)} maxLength={255}/></label>
      <details className="border rounded p-3 dark:border-gray-700"><summary className="cursor-pointer text-sm">{l('Gelişmiş ayarlar','Advanced settings')}</summary><div className="grid gap-3 md:grid-cols-2 mt-3">
        <label className="text-sm">SSH port<input className={field} type="number" min={1} max={65535} required value={port} onChange={e=>{setPort(e.target.value);resetHost()}}/></label>
        <label className="block text-sm">{l('Grup','Group')}<input className={field} value={group} onChange={e=>setGroup(e.target.value)} maxLength={100}/></label>
        <label className="block text-sm">{l('Aralık (dk)','Interval (min)')}<input className={field} type="number" min={1} max={1440} required value={interval} onChange={e=>setInterval(Number(e.target.value))}/></label>
        <label className="text-sm md:col-span-2">{l('Dosya yolu','File path')}<input className={field} value={path} required onChange={e=>{setPath(e.target.value);resetTest()}} maxLength={512}/></label>
        <label className="flex gap-2 text-sm"><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>{l('Otomatik kontrol','Automatic checks')}</label>
        {hostKey && <button type="button" className={button} onClick={resetHost}>{l('Sunucu kimliğini yeniden doğrula','Reverify host identity')}</button>}
      </div></details>
      {candidate && <div className="border border-amber-400 rounded p-3 space-y-2"><p className="font-medium text-sm">{l('İlk bağlantı: sunucu kimliğini doğrula','First connection: verify server identity')}</p><p className="text-xs">{l('Bu parmak izini güvenilir sunucu konsolu veya yöneticinin verdiği değerle karşılaştır. Henüz şifre gönderilmedi.','Compare this fingerprint with a trusted server console or administrator. No password has been sent yet.')}</p><code className="text-xs break-all">{candidate.algorithm} · {candidate.fingerprint}</code><div className="flex gap-2"><button type="button" className={primary} onClick={()=>{const key=candidate.host_key;setHostKey(key);setCandidate(null);void test(key)}}>{l('Doğruladım, bağlantıyı test et','Verified, test connection')}</button><button type="button" className={button} onClick={()=>setCandidate(null)}>{l('Reddet','Reject')}</button></div></div>}
      {error && <p className="text-sm text-red-600 dark:text-red-400" role="alert">{error}</p>}
      {tested && <p className="text-sm text-emerald-700 dark:text-emerald-400">{l('SSH bağlantısı başarılı.','SSH connection successful.')}</p>}
      <div className="flex flex-wrap justify-end gap-2 border-t border-gray-200 dark:border-gray-700 pt-4"><button type="button" className={button} disabled={!!candidate} onClick={()=>void test()}>{busy?l('İşlem sürüyor…','Working…'):l('Bağlantıyı test et','Test connection')}</button><button type="submit" className={primary} disabled={!!candidate || (!tested && !(sameIdentity && !password && server?.configured && path.trim()===server.file_path))}>{l('Kaydet','Save')}</button><button type="button" className={button} onClick={onClose}>{l('İptal','Cancel')}</button></div>
    </fieldset>
  </form></Modal>
}
export default function MonitoringPage() {
  const {i18n} = useTranslation()
  const tr = i18n.language.toLowerCase().startsWith('tr')
  const l = (a:string,b:string) => tr ? a : b
  const qc = useQueryClient()
  const {data: servers = [], isLoading, isError, isFetching} = useQuery({queryKey:['monitoring-servers'],queryFn:monitoringApi.list,refetchInterval:15000})
  // Mirrors the backend 'monitoring' permission module (role defaults + overrides).
  const {data:perms}=useMyEffectivePermissions()
  const mon=perms?.permissions?.monitoring
  const canCreate=!!mon?.create, canEdit=!!mon?.edit, canDelete=!!mon?.delete
  const [view,setView]=useState<'card'|'table'>('card')
  const [search,setSearch] = useState('')
  const [filter,setFilter] = useState('all')
  const [selected,setSelected] = useState<string|null>(null)
  const [adding,setAdding] = useState(false)
  const [editing,setEditing] = useState<string|null>(null)
  const [checking,setChecking] = useState<string|null>(null)
  const [error,setError] = useState('')
  const [lastRun,setLastRun] = useState('')
  const [progress,setProgress]=useState('')
  const checkLock=useRef(false)
  function status(s:Server) { return !s.active ? 'inactive' : s.result?.status==='online'?'online':s.result?'down':'unchecked' }
  const statusName: Record<string,string> = {online:'Up',down:'Down',unchecked:l('Kontrol edilmedi','Unchecked'),inactive:l('Pasif','Inactive')}
  const over = (s:Server,k:'cpu'|'ram'|'disk') => s.result?.status==='online' && (s.result[k]??0)>=(k==='ram'?90:85)
  const high = (s:Server) => over(s,'cpu') || over(s,'ram') || over(s,'disk')
  const visible = servers.filter(s => [s.name,s.host,s.owner,s.group_name,snapshot(s)?.package?.version,snapshot(s)?.patch?.version].join(' ').toLowerCase().includes(search.toLowerCase()) && (filter==='all' || (filter==='alert' ? high(s) : filter==='cpu'||filter==='ram'||filter==='disk' ? over(s,filter) : status(s)===filter)))
  const editServer = servers.find(s=>s.id===editing)
  const detail = servers.find(s=>s.id===selected)
  async function check(ids: string[]) {
    if(checkLock.current || !ids.length) return
    checkLock.current=true
    setChecking(ids.length===1 ? ids[0] : 'all'); setError(''); setLastRun('')
    let ok=0,failed=0
    try {
      for(let i=0;i<ids.length;i++) {
        setProgress(l(`Ölçülüyor ${i+1}/${ids.length}`,`Checking ${i+1}/${ids.length}`))
        try {
          const result=await monitoringApi.check(ids[i]); if(result.result?.status==='online') ok++; else failed++
          qc.setQueryData<Server[]>(['monitoring-servers'],old=>old?.map(s=>s.id===result.id?result:s))
        } catch(e) { failed++; setError(describeError(e,l('Kontrol başarısız.','Check failed.'))) }
      }
      await qc.invalidateQueries({queryKey:['monitoring-servers']})
      setLastRun(l(`${ok} kontrol tamamlandı, ${failed} kontrol başarısız.`,`${ok} checks completed, ${failed} checks failed.`))
    } finally {checkLock.current=false;setChecking(null);setProgress('')}
  }

  async function remove(s:Server) {
    if(!canDelete || checking || !window.confirm(l(`${s.name} ve izleme geçmişi silinsin mi?`, `Delete ${s.name} and its monitoring history?`))) return
    setError('')
    try { await monitoringApi.remove(s.id); if(selected===s.id) setSelected(null); if(editing===s.id) setEditing(null); await qc.invalidateQueries({queryKey:['monitoring-servers']}) }
    catch(e) {setError(describeError(e,l('Silinemedi.','Could not delete.')))}
  }
  function actions(s:Server) {return <div className="flex flex-wrap items-center gap-1">{canEdit&&<button className={`${button} !px-2 !py-1 !text-xs`} title={l('Şimdi ölç','Check now')} aria-label={l('Şimdi ölç','Check now')} disabled={!!checking||!s.configured} onClick={()=>void check([s.id])}><RefreshCw className={`w-3.5 h-3.5 ${checking===s.id?'animate-spin':''}`}/></button>}<button className={`${button} !px-2 !py-1 !text-xs`} onClick={()=>setSelected(s.id)}>{l('Detay','Details')}</button>{canEdit&&<button className={`${button} !px-2 !py-1 !text-xs`} title={l('Sunucuyu düzenle','Edit server')} aria-label={l('Sunucuyu düzenle','Edit server')} onClick={()=>{setSelected(null);setAdding(false);setEditing(s.id)}}><Pencil className="h-3.5 w-3.5"/></button>}{canDelete&&<button className={`${button} !px-2 !py-1 !text-xs`} disabled={!!checking} title={l('Sil','Delete')} aria-label={l('Sil','Delete')} onClick={()=>void remove(s)}><Trash2 className="h-3.5 w-3.5"/></button>}</div>}
  function statusText(s:Server) {return <span className={`text-xs font-semibold ${status(s)==='online'?'text-emerald-700 dark:text-emerald-400':status(s)==='down'?'text-red-600 dark:text-red-400':'text-gray-500 dark:text-gray-400'}`}>{statusName[status(s)]}</span>}
  function exportCsv() {
    const cell=(v:unknown)=> {const t=String(v??''); return '"'+(/^[\s]*[=+@-]/.test(t)?"'"+t:t).replace(/"/g,'""')+'"'}
    const rows=[['Name','Host','Owner','Group','Status','Package','Patch','CPU','RAM','Disk','Swap','Last check'],...visible.map(s=>[s.name,s.host,s.owner,s.group_name,status(s),s.result?.package?.version,s.result?.patch?.version,s.result?.cpu,s.result?.ram,s.result?.disk,s.result?.swap,s.checked_at])]
    const url=URL.createObjectURL(new Blob(['\ufeff'+rows.map(r=>r.map(cell).join(';')).join('\r\n')],{type:'text/csv;charset=utf-8'})); const a=document.createElement('a'); a.href=url;a.download='monitoring.csv';a.click();URL.revokeObjectURL(url)
  }
  return <div className="space-y-5 p-4 md:p-6 max-w-[1600px] mx-auto text-gray-900 dark:text-gray-100">
    <div className="flex flex-wrap gap-3 items-center justify-between"><div><h1 className="text-2xl font-semibold flex items-center gap-2"><Activity className="w-6 h-6"/> Server Monitoring</h1><p className="text-sm text-gray-500 dark:text-gray-400 mt-1">{l('Sunucu, kaynak, paket ve container takibi','Server, resource, package and container monitoring')}</p></div><div className="flex flex-wrap gap-2">{canCreate&&<button className={primary} onClick={()=>{setSelected(null);setEditing(null);setAdding(true)}}><Plus className="h-4 w-4"/>{l('Sunucu ekle','Add server')}</button>}<button className={button} onClick={exportCsv}>{l('CSV dışa aktar','Export CSV')}</button>{canEdit&&<button className={primary} disabled={!!checking || !servers.some(s=>s.configured&&s.active)} onClick={()=>void check(servers.filter(s=>s.configured&&s.active).map(s=>s.id))}>{checking ? (progress||l('Ölçülüyor…','Checking…')) : l('Tümünü şimdi ölç','Check all now')}</button>}</div></div>
    {adding && <Editor key="new" server={null} tr={tr} onNotice={setError} onClose={()=>setAdding(false)}/>}
    {editServer && <Editor key={editServer.id} server={editServer} tr={tr} onNotice={setError} onClose={()=>setEditing(null)}/>}
    <div className="grid gap-3 grid-cols-2 sm:grid-cols-3 xl:grid-cols-6">{[
      {label:l('Toplam sunucu','Total'),value:servers.length,key:'all'},
      {label:'Up',value:servers.filter(s=>status(s)==='online').length,key:'online'},
      {label:'Down',value:servers.filter(s=>status(s)==='down').length,key:'down'},
      {label:l('Yüksek CPU','High CPU'),value:servers.filter(s=>over(s,'cpu')).length,key:'cpu'},
      {label:l('Yüksek RAM','High RAM'),value:servers.filter(s=>over(s,'ram')).length,key:'ram'},
      {label:l('Yüksek disk','High disk'),value:servers.filter(s=>over(s,'disk')).length,key:'disk'},
    ].map(k=><button key={k.key} onClick={()=>setFilter(k.key)} className={`${panel} text-left ${filter===k.key?'ring-2 ring-primary-500':''}`}><p className="text-sm text-gray-500 dark:text-gray-400">{k.label}</p><p className="text-2xl font-bold">{k.value}</p></button>)}</div>
    {(servers.some(high)||servers.some(s=>status(s)==='down')) && <div className="flex items-center gap-2 rounded border border-amber-400 bg-amber-50 dark:bg-amber-950/40 p-3 text-sm text-amber-800 dark:text-amber-200"><AlertTriangle className="h-4 w-4"/>{l('Erişim, bağlantı veya yüksek kaynak uyarısı var (CPU/disk ≥85%, RAM ≥90%).','Connectivity or high usage warning (CPU/disk ≥85%, RAM ≥90%).')}</div>}
    <div className="flex flex-wrap items-center gap-2"><input className={`${field} max-w-sm`} placeholder={l('Sunucu, IP, sahip veya versiyon ara','Search server, IP, owner or version')} value={search} onChange={e=>setSearch(e.target.value)}/><select className={`${field} max-w-[220px]`} value={filter} onChange={e=>setFilter(e.target.value)}><option value="all">{l('Tümü','All')}</option>{Object.entries(statusName).map(([key,label])=><option value={key} key={key}>{label}</option>)}{[['cpu','CPU'],['ram','RAM'],['disk',l('Disk','Disk')]].map(([k,v])=><option value={k} key={k}>{l('Yüksek','High')} {v}</option>)}<option value="alert">{l('Tüm kaynak uyarıları','All usage warnings')}</option></select><div className="inline-flex gap-1"><button className={view==='card'?primary:button} onClick={()=>setView('card')}>{l('Kart','Cards')}</button><button className={view==='table'?primary:button} onClick={()=>setView('table')}>{l('Tablo','Table')}</button></div><span className="text-xs text-gray-500 dark:text-gray-400 ml-auto">{isFetching?l('Liste güncelleniyor…','Refreshing list…'):l('Liste otomatik yenilenir · 15 sn','List auto-refresh · 15 sec')}</span></div>
    {error && <p className="text-red-600 dark:text-red-400 text-sm" role="alert">{error}</p>}{lastRun && <p className="text-sm text-gray-500 dark:text-gray-400">{lastRun}</p>}
    {view==='card'?<div className="grid gap-2 grid-cols-1">{visible.map(s=>{const r=snapshot(s);return <article key={s.id} className={`${panel} !p-3 space-y-2`}>
      <div className="flex justify-between items-center gap-3"><div className="min-w-0 flex flex-wrap items-center gap-x-2"><div className="flex items-center gap-1.5 text-sm font-semibold"><ServerIcon className="w-4 h-4 shrink-0 text-gray-500 dark:text-gray-400"/>{s.name}</div><div className="text-xs text-gray-500 dark:text-gray-400">{[`${s.host}:${s.port}`,s.owner,s.group_name].filter(Boolean).join(' · ')}</div></div>{statusText(s)}</div>
      {s.result?.error&&<p className="text-xs text-red-600 dark:text-red-400">{sshError(s.result.error,tr)}{s.result.exit_code==null?'':` (SSH exit ${s.result.exit_code})`}</p>}
      {s.result?.status!=='online'&&r&&<p className="text-xs text-amber-700 dark:text-amber-300">{l('Güncel değil — son başarılı ölçüm','Stale — last successful sample')} · {date(s.result?.last_success_at||null,tr?'tr-TR':'en-US')}</p>}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-2 border-y border-gray-200 dark:border-gray-700 py-2"><div className="min-w-0"><p className="text-xs text-gray-500 dark:text-gray-400">Package</p><p className="text-sm font-semibold break-all">{displayPackage(r)}</p>{r?.history_status==='unavailable'&&<span className="text-xs text-amber-700 dark:text-amber-300">{l('Paket dosyası okunamadı','Package file unavailable')}</span>}</div>
      <div className="grid grid-cols-3 gap-3">{([['CPU',r?.cpu],['RAM',r?.ram],['Disk',r?.disk]] as [string,number|null|undefined][]).map(([label,value])=><div key={label} className="text-xs min-w-0"><p className="text-gray-500 dark:text-gray-400">{label}</p><Metric value={value}/>{label==='Disk'&&<p className="mt-1 text-xs text-gray-500 dark:text-gray-400">{diskSize(r?.disk_available_kib)} {l('boş','free')}</p>}</div>)}</div></div>
      <div className="flex flex-wrap items-center justify-between gap-2"><RuntimeSummary result={r} tr={tr}/><span className="text-xs text-gray-500 dark:text-gray-400">{date(s.checked_at,tr?'tr-TR':'en-US')} · {s.enabled?`${l('Otomatik','Auto')} / ${s.interval_minutes} min`:l('Otomatik kapalı','Auto off')}</span>{actions(s)}</div>
    </article>})}</div>:<div className={`${panel} !p-0 overflow-x-auto`}><table className="w-full text-xs text-left"><thead className="bg-gray-50 dark:bg-gray-800 text-gray-500 dark:text-gray-400"><tr>{[l('Sunucu','Server'),l('Durum','Status'),'Package','CPU','RAM','Disk',l('Container’lar','Containers'),l('İşlemler','Actions')].map(h=><th key={h} className="p-2 font-medium">{h}</th>)}</tr></thead><tbody>{visible.map(s=>{const r=snapshot(s);return <tr key={s.id} className="border-t border-gray-200 dark:border-gray-700"><td className="p-2"><p className="font-semibold">{s.name}</p><p className="text-gray-500 dark:text-gray-400">{s.host}:{s.port}</p></td><td className="p-2">{statusText(s)}{s.result?.status!=='online'&&r&&<p className="text-amber-700 dark:text-amber-300">{l('Eski ölçüm','Stale')}</p>}</td><td className="p-2 break-all min-w-[130px]">{displayPackage(r)}{r?.history_status==='unavailable'&&<p className="text-amber-700 dark:text-amber-300">{l('Dosya okunamadı','File unavailable')}</p>}</td><td className="p-2">{r?.cpu==null?'—':`${r.cpu}%`}</td><td className="p-2">{r?.ram==null?'—':`${r.ram}%`}</td><td className="p-2 whitespace-nowrap">{r?.disk==null?'—':`${r.disk}%`}<p className="text-gray-500 dark:text-gray-400">{diskSize(r?.disk_available_kib)} {l('boş','free')}</p></td><td className="p-2"><RuntimeSummary result={r} tr={tr}/></td><td className="p-2 min-w-[130px]">{actions(s)}</td></tr>})}</tbody></table></div>}
    {!visible.length && <div className={`${panel} text-center text-sm text-gray-500 dark:text-gray-400 p-8`}>{isLoading?l('Yükleniyor…','Loading…'):isError?l('Sunucu listesi alınamadı.','Could not load servers.'):l('Sunucu yok. Sunucu ekle butonunu kullan veya filtreyi temizle.','No servers. Use Add server or clear filters.')}</div>}
    {detail && !editing && !adding && <Detail key={detail.id} server={detail} tr={tr} onClose={()=>setSelected(null)} onEdit={()=>{setAdding(false);setEditing(detail.id)}} onRemove={()=>void remove(detail)} onCheck={()=>void check([detail.id])} checking={!!checking} canEdit={canEdit} canDelete={canDelete}/>}
    <p className="text-xs text-gray-500 dark:text-gray-400">{l('Kontrol sonuçları son ölçümdür; ağ hatası sunucunun kapalı olduğunu kesin olarak göstermez. Otomatik kontroller yalnızca etkinleştirilen sunucularda çalışır.','Results are last observations; network errors do not prove the server is powered off. Scheduled checks run only for enabled servers.')}</p>
  </div>
}
