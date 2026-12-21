import apiClient from './client'
export interface HistoryEntry { kind: 'package' | 'patch' | 'legacy'; version: string; installed_at: string | null }
export interface Sample {at:string; status:string; cpu?:number|null; ram?:number|null; disk?:number|null; swap?:number|null; error?:string|null}
export interface RuntimeResult { status: 'ok' | 'unavailable' | 'not_installed' | 'alias'; containers: string[]; total?:number; up?:number; down?:number }
export interface ProbeResult { status: 'online' | 'unreachable' | 'error'; error?: string; exit_code?:number; hostname?:string; cores?:number; memory_kib?:number; disk_total_kib?:number; disk_used_kib?:number; disk_available_kib?:number; runtimes?: Partial<Record<'docker' | 'podman', RuntimeResult>>; docker_status?:'ok'|'unavailable'|'not_installed'; partial?:boolean; last_success_at?:string|null; last_success?:ProbeResult; cpu?: number | null; ram?: number | null; disk?:number|null; swap?:number|null; uptime?:number; kernel?:string; os?:string; processes?:string[]; containers?:string[]; history_status?: 'ok' | 'unavailable'; history?: HistoryEntry[]; package?: HistoryEntry | null; patch?: HistoryEntry | null }
export interface Server { id: string; name: string; owner: string; group_name:string; active: boolean; host: string; port: number; username: string; has_password: boolean; host_key: string; file_path: string; notes: string; enabled: boolean; interval_minutes: number; configured: boolean; checked_at: string | null; result: ProbeResult | null; changes: {observed_at: string; history: HistoryEntry[]}[]; samples:Sample[] }
export interface TargetSettings { name:string; owner:string; group_name:string; host: string; port: number; username: string; password: string | null; clear_password: boolean; host_key: string; file_path: string; notes?: string; enabled: boolean; interval_minutes: number }
export const monitoringApi = {
  discover: (host:string,port:number) => apiClient.post<{host_key:string;fingerprint:string;algorithm:string}>('/monitoring/discover-host-key',{host,port},{timeout:30000}).then(r=>r.data),
  test: (settings: Pick<TargetSettings,'host'|'port'|'username'|'password'|'host_key'|'file_path'> & {server_id?:string}) => apiClient.post<{status:string;error:string|null;exit_code?:number|null;hostname?:string|null}>('/monitoring/test-connection',settings,{timeout:60000}).then(r=>r.data),
  list: () => apiClient.get<Server[]>('/monitoring/servers').then(r => r.data),
  create: (settings:TargetSettings) => apiClient.post<Server>('/monitoring/servers',settings).then(r=>r.data),
  save: (id: string, settings: TargetSettings) => apiClient.put<Server>(`/monitoring/servers/${id}/settings`, settings).then(r => r.data),
  saveNotes: (id:string,notes:string) => apiClient.patch<Server>(`/monitoring/servers/${id}/notes`, {notes}).then(r=>r.data),
  remove: (id:string) => apiClient.delete(`/monitoring/servers/${id}`),
  check: (id: string) => apiClient.post<Server>(`/monitoring/servers/${id}/check`, {}, { timeout: 60000 }).then(r => r.data),
}
