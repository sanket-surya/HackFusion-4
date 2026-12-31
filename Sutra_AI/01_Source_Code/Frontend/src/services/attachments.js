function openStore() {
  return new Promise((resolve,reject)=>{
    const request=indexedDB.open('resolve-attachments',1)
    request.onupgradeneeded=()=>request.result.createObjectStore('files')
    request.onsuccess=()=>resolve(request.result)
    request.onerror=()=>reject(request.error)
  })
}
export async function saveAttachment(file) {
  const db=await openStore()
  const id=crypto.randomUUID()
  await new Promise((resolve,reject)=>{
    const tx=db.transaction('files','readwrite')
    tx.objectStore('files').put(file,id)
    tx.oncomplete=resolve
    tx.onerror=()=>reject(tx.error)
    tx.onabort=()=>reject(tx.error)
  }).finally(()=>db.close())
  return {id,name:file.name,type:file.type,size:file.size,lastModified:file.lastModified}
}
export async function readAttachment(id) {
  const db=await openStore()
  return new Promise((resolve,reject)=>{
    const tx=db.transaction('files','readonly')
    const request=tx.objectStore('files').get(id)
    request.onsuccess=()=>resolve(request.result)
    request.onerror=()=>reject(request.error)
    tx.oncomplete=()=>db.close()
    tx.onerror=()=>{db.close();reject(tx.error)}
  })
}
