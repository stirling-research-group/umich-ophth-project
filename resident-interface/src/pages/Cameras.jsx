import { useEffect, useMemo, useRef, useState } from 'react'
import CalibrationOverlay from '../components/CalibrationOverlay'
import CameraPreview from '../components/CameraPreview'
import SectionHeader from '../components/SectionHeader'
import StatusPill from '../components/StatusPill'

import { stationFetch } from '../stationApi'

function mergeCameraInventory(previousCameras, availableCameras) {
  const refreshedIds = new Set(availableCameras.map((camera) => camera.id))
  const previousById = Object.fromEntries(previousCameras.map((camera) => [camera.id, camera]))
  const refreshedCameras = availableCameras.map((camera) => {
    const previous = previousById[camera.id]
    if (!previous || camera.availability === 'available') return camera
    return {
      ...previous,
      ...camera,
      width: camera.width ?? previous.width,
      height: camera.height ?? previous.height,
      fps: camera.fps ?? previous.fps,
    }
  })
  const omittedCameras = previousCameras
    .filter((camera) => !refreshedIds.has(camera.id))
    .map((camera) => ({
      ...camera,
      connected: false,
      present: false,
      source_error: null,
      availability: 'disconnected',
      width: null,
      height: null,
      fps: null,
    }))
  return [...refreshedCameras, ...omittedCameras]
}

function CameraCard({
  title,
  purpose,
  value,
  options,
  onChange,
  status,
  resolution,
  fps,
  isLoading,
  cameraDetected,
  sourceError,
  emptyMessage,
}) {
  const [previewFailed, setPreviewFailed] = useState(false)
  const [showGuide, setShowGuide] = useState(false)
  const displayedStatus = previewFailed && value !== null ? 'Needs Attention' : status
  const statusTone = displayedStatus === 'Ready'
    ? 'success'
    : ['Busy', 'Detected'].includes(displayedStatus) ? 'neutral' : 'warning'

  useEffect(() => {
    setPreviewFailed(false)
  }, [value])

  return (
    <section className='card'>
      <div className='camera-title-row'>
        <div>
          <h3>{title}</h3>
          <p className='muted'>{purpose}</p>
        </div>
        <StatusPill tone={statusTone}>{displayedStatus}</StatusPill>
      </div>

      <div className='camera-preview large'>
        {isLoading && !cameraDetected ? (
          <span>Scanning cameras...</span>
        ) : value === null ? (
          <span>Select a camera to see its live preview.</span>
        ) : typeof value === 'number' ? (
          <span>Legacy camera index needs reassignment to a stable physical device.</span>
        ) : !cameraDetected ? (
          <span>{sourceError || 'Selected camera is disconnected or unavailable. Reconnect it and rescan cameras.'}</span>
        ) : (
          <CameraPreview
            key={value}
            cameraId={value}
            onFailureChange={setPreviewFailed}
            overlay={showGuide && <CalibrationOverlay />}
          />
        )}
      </div>

      {typeof value === 'string' && cameraDetected && (
        <label className='calibration-guide-toggle'>
          <input type='checkbox' checked={showGuide} onChange={(event) => setShowGuide(event.target.checked)} />
          Show calibration guide
        </label>
      )}

      <label className='field'>
        <span>Camera device</span>
        <select value={value ?? ''} onChange={(event) => onChange(event.target.value === '' ? null : event.target.value)} disabled={isLoading || (options.length === 0 && typeof value !== 'number')}>
          <option value=''>Not assigned</option>
          {typeof value === 'number' ? (
            <option value={String(value)}>Legacy camera index {value} — reassign required</option>
          ) : null}
          {options.map((camera) => (
            <option key={camera.id} value={camera.id} disabled={camera.disabled}>
              {camera.label}
            </option>
          ))}
        </select>
      </label>

      <div className='camera-meta'>
        <span>Detected resolution</span>
        <strong>{resolution}</strong>
        <span>Detected frame rate</span>
        <strong>{fps}</strong>
      </div>

      {emptyMessage ? <div className='notice'>{emptyMessage}</div> : null}
    </section>
  )
}

export default function Cameras() {
  const [cameras, setCameras] = useState([])
  const [hasScanned, setHasScanned] = useState(false)
  const [sideCameraId, setSideCameraId] = useState(null)
  const [rearCameraId, setRearCameraId] = useState(null)
  const [isScanning, setIsScanning] = useState(true)
  const [isSaving, setIsSaving] = useState(false)
  const [error, setError] = useState('')
  const [saveMessage, setSaveMessage] = useState('')
  const scanControllerRef = useRef(null)
  const scanRequestIdRef = useRef(0)

  const cameraLookup = useMemo(
    () => Object.fromEntries(cameras.map((camera) => [camera.id, camera])),
    [cameras],
  )

  const duplicateSelection = sideCameraId !== null && rearCameraId !== null && sideCameraId === rearCameraId

  const sideCamera = sideCameraId !== null ? cameraLookup[sideCameraId] ?? null : null
  const rearCamera = rearCameraId !== null ? cameraLookup[rearCameraId] ?? null : null

  const getCameraStatus = (camera, duplicate, value) => {
    if (typeof value === 'number' || !camera || !camera.connected || duplicate) return 'Needs Attention'
    if (camera.availability === 'busy') return 'Busy'
    if (camera.availability === 'starting') return 'Starting'
    if (camera.availability === 'detected') return 'Detected'
    if (camera.availability === 'unavailable') return 'Needs Attention'
    return 'Ready'
  }
  const sideStatus = getCameraStatus(sideCamera, duplicateSelection, sideCameraId)
  const rearStatus = getCameraStatus(rearCamera, duplicateSelection, rearCameraId)

  const sideResolution = sideCamera ? `${sideCamera.width ?? '—'} × ${sideCamera.height ?? '—'}` : 'Not detected'
  const rearResolution = rearCamera ? `${rearCamera.width ?? '—'} × ${rearCamera.height ?? '—'}` : 'Not detected'
  const sideFps = sideCamera ? (sideCamera.fps ? `${sideCamera.fps} fps` : 'FPS unavailable') : 'Not detected'
  const rearFps = rearCamera ? (rearCamera.fps ? `${rearCamera.fps} fps` : 'FPS unavailable') : 'Not detected'

  const duplicateNames = cameras.reduce((counts, camera) => {
    counts[camera.display_name] = (counts[camera.display_name] || 0) + 1
    return counts
  }, {})
  const duplicateIndexes = {}
  const cameraOptions = cameras.filter((c) => c.connected || c.source_error || [sideCameraId, rearCameraId].includes(c.id)).map((camera) => {
    duplicateIndexes[camera.display_name] = (duplicateIndexes[camera.display_name] || 0) + 1
    const name = camera.display_name || `Camera ${camera.backend_index ?? '?'}`
    const duplicateLabel = duplicateNames[name] > 1 ? ` (${duplicateIndexes[name]})` : ''
    return {
      id: camera.id,
      disabled: !camera.connected && !camera.present,
      label: `${name}${duplicateLabel} — ${camera.source_error || (camera.connected ? camera.availability : 'disconnected')}${camera.width ? ` — ${camera.width} × ${camera.height} @ ${camera.fps ? `${camera.fps} fps` : 'fps n/a'}` : ''}`,
    }
  })

  const filteredSideOptions = cameraOptions.filter((camera) => camera.id !== rearCameraId)
  const filteredRearOptions = cameraOptions.filter((camera) => camera.id !== sideCameraId)

  const loadSavedConfig = async (signal) => {
    try {
      const response = await stationFetch('/camera-config', { signal })
      if (!response.ok) {
        throw new Error('Saved station configuration could not be loaded.')
      }

      const config = await response.json()
      setSideCameraId(config.side_camera_id ?? null)
      setRearCameraId(config.rear_camera_id ?? null)
      setCameras((previousCameras) => {
        const knownIds = new Set(previousCameras.map((camera) => camera.id))
        const configuredIds = [config.side_camera_id, config.rear_camera_id]
          .filter((cameraId) => typeof cameraId === 'string' && !knownIds.has(cameraId))
        return [
          ...previousCameras,
          ...configuredIds.map((cameraId) => ({
            id: cameraId,
            display_name: `Configured camera`,
            backend_index: null,
            width: null,
            height: null,
            fps: null,
            connected: false,
            availability: 'disconnected',
          })),
        ]
      })
      return config
    } catch (loadError) {
      if (!signal?.aborted) {
        setError(loadError.message || 'Saved station configuration could not be loaded.')
      }
    }
  }

  const scanCameras = async () => {
    const requestId = scanRequestIdRef.current + 1
    scanRequestIdRef.current = requestId
    scanControllerRef.current?.abort()
    const controller = new AbortController()
    scanControllerRef.current = controller
    setIsScanning(true)
    setError('')
    setSaveMessage('')

    try {
      await new Promise((resolve) => {
        window.requestAnimationFrame(() => window.requestAnimationFrame(resolve))
      })
      const response = await stationFetch('/cameras/rescan', {
        method: 'POST',
        signal: controller.signal,
      })
      if (!response.ok) {
        throw new Error('The station service is unavailable or returned an error.')
      }

      const payload = await response.json()
      const availableCameras = Array.isArray(payload.cameras) ? payload.cameras : []
      setCameras((previousCameras) => mergeCameraInventory(previousCameras, availableCameras))
      setHasScanned(true)
    } catch (scanError) {
      if (!controller.signal.aborted) {
        setError(scanError.message || 'Could not reach the station service. Start the backend and try again.')
      }
    } finally {
      if (requestId === scanRequestIdRef.current) {
        setIsScanning(false)
        scanControllerRef.current = null
      }
    }
  }

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    const bootstrap = async () => {
      try {
        await loadSavedConfig(controller.signal)
        if (!active) return
        const response = await stationFetch('/cameras', { signal: controller.signal })
        if (!response.ok) {
          throw new Error('The station service is unavailable or returned an error.')
        }
        const payload = await response.json()
        const availableCameras = Array.isArray(payload.cameras) ? payload.cameras : []
        setCameras((previousCameras) => mergeCameraInventory(previousCameras, availableCameras))
        setHasScanned(true)
        setIsScanning(false)
      } catch (loadError) {
        if (!controller.signal.aborted) {
          setError(loadError.message || 'Saved station configuration could not be loaded.')
          setIsScanning(false)
        }
      }
    }

    bootstrap()
    return () => {
      active = false
      controller.abort()
      scanControllerRef.current?.abort()
    }
  }, [])

  useEffect(() => {
    if (!hasScanned) return undefined

    let active = true
    const refreshCachedStatus = async () => {
      try {
        const response = await stationFetch('/cameras')
        if (!response.ok) {
          throw new Error('The station service could not refresh camera status.')
        }
        const payload = await response.json()
        const availableCameras = Array.isArray(payload.cameras) ? payload.cameras : []
        if (active) {
          setCameras((previousCameras) => mergeCameraInventory(previousCameras, availableCameras))
        }
      } catch (statusError) {
        if (active) {
          setError(statusError.message || 'Camera status could not be refreshed.')
        }
      }
    }

    const timer = window.setInterval(refreshCachedStatus, 2000)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [hasScanned])

  const saveConfig = async () => {
    if (duplicateSelection) {
      setError('The same camera cannot be assigned to both Side and Rear views.')
      return
    }
    if (typeof sideCameraId === 'number' || typeof rearCameraId === 'number') {
      setError('Legacy camera index assignments are ambiguous. Select the physical camera for each assigned view before saving.')
      return
    }

    setIsSaving(true)
    setError('')
    setSaveMessage('')

    try {
      const response = await stationFetch('/camera-config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          side_camera_id: typeof sideCameraId === 'string' ? sideCameraId : null,
          rear_camera_id: typeof rearCameraId === 'string' ? rearCameraId : null,
        }),
      })

      const payload = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(payload.detail || 'The station configuration could not be saved.')
      }

      setSaveMessage('Station configuration saved locally.')
    } catch (saveError) {
      setError(saveError.message || 'Could not save the station configuration.')
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <>
      <SectionHeader
        title='Cameras'
        description='Choose which connected cameras are assigned to each station view.'
        action={
          <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap' }}>
            <button className='button secondary' onClick={scanCameras} disabled={isScanning}>
              {isScanning ? 'Scanning...' : 'Rescan Cameras'}
            </button>
            <button className='button primary' onClick={saveConfig} disabled={isScanning || isSaving}>
              {isSaving ? 'Saving...' : 'Save station configuration'}
            </button>
          </div>
        }
      />

      {error ? <div className='notice' style={{ borderColor: '#f2c4c4', background: '#fff3f3', color: '#8a2f2f' }}>{error}</div> : null}
      {saveMessage ? <div className='notice'>{saveMessage}</div> : null}
      {!isScanning && hasScanned && !cameras.some((camera) => camera.connected) && !error ? (
        <div className='notice'>No cameras were detected. Plug in a USB camera and use “Rescan Cameras” to check again.</div>
      ) : null}
      {duplicateSelection ? (
        <div className='notice'>The same camera cannot be selected for both the Side and Rear views.</div>
      ) : null}

      <div className='grid two'>
        <CameraCard
          title='Side view'
          // purpose='Neck extension + forward lean'
          value={sideCameraId}
          options={filteredSideOptions}
          onChange={(nextValue) => {
            setSaveMessage('')
            setError('')
            setSideCameraId(nextValue)
          }}
          status={sideStatus}
          resolution={sideResolution}
          fps={sideFps}
          isLoading={isScanning}
          sourceError={sideCamera?.source_error}
          cameraDetected={Boolean(sideCamera?.connected)}
          emptyMessage={cameras.length === 0 ? 'No camera available for this view.' : ''}
        />
        <CameraCard
          title='Rear / rear-oblique view'
          // purpose='Shoulder hiking + lateral lean'
          value={rearCameraId}
          options={filteredRearOptions}
          onChange={(nextValue) => {
            setSaveMessage('')
            setError('')
            setRearCameraId(nextValue)
          }}
          status={rearStatus}
          resolution={rearResolution}
          fps={rearFps}
          isLoading={isScanning}
          sourceError={rearCamera?.source_error}
          cameraDetected={Boolean(rearCamera?.connected)}
          emptyMessage={cameras.length === 0 ? 'No camera available for this view.' : ''}
        />
      </div>
    </>
  )
}
