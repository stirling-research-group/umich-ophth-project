import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import CalibrationOverlay from '../components/CalibrationOverlay'
import CameraPreview from '../components/CameraPreview'
import { viewName } from '../components/CameraViewSwitch'
import SectionHeader from '../components/SectionHeader'
import { stationRequest } from '../stationApi'

export default function NeutralPosture() {
  const [cameraIds, setCameraIds] = useState(null)
  const [loadError, setLoadError] = useState('')
  const [preferredView, setPreferredView] = useState('side')
  const [showGuide, setShowGuide] = useState(true)

  useEffect(() => {
    const controller = new AbortController()
    const options = { signal: controller.signal }
    let refreshTimer
    async function loadCameras() {
      try {
        const [config, inventory] = await Promise.all([
          stationRequest('/camera-config', options),
          stationRequest('/cameras', options),
        ])
        const readyIds = new Set(inventory.cameras
          .filter((camera) => camera.connected && camera.availability === 'available')
          .map((camera) => camera.id))
        const assigned = {}
        for (const view of ['side', 'rear']) {
          const id = config[`${view}_camera_id`]
          if (typeof id === 'string' && readyIds.has(id)) assigned[view] = id
        }
        if (controller.signal.aborted) return
        setCameraIds(assigned)
        setPreferredView((current) => assigned[current] ? current : Object.keys(assigned)[0] ?? 'side')
        setLoadError('')
      } catch (error) {
        if (!controller.signal.aborted) setLoadError(error.message || 'Could not load station cameras.')
      } finally {
        if (!controller.signal.aborted) refreshTimer = window.setTimeout(loadCameras, 2000)
      }
    }
    loadCameras()
    return () => {
      controller.abort()
      window.clearTimeout(refreshTimer)
    }
  }, [])

  const views = Object.keys(cameraIds ?? {})
  const view = views.includes(preferredView) ? preferredView : views[0]
  const cameraId = cameraIds?.[view]

  return (
    <>
      <SectionHeader title='Neutral Posture' description='Use the live preview to get into position before starting a session.' />
      <div className='grid two neutral-layout'>
        <section className='card'>
          <div className='neutral-camera-heading'>
            <h3>Live camera</h3>
            {cameraId && (
              <label className='neutral-view-selector'>
                Camera view:
                <select value={view} onChange={(event) => setPreferredView(event.target.value)} disabled={views.length === 1}>
                  {views.map((role) => <option key={role} value={role}>{viewName(role)}</option>)}
                </select>
              </label>
            )}
          </div>
          <div className='camera-preview large neutral-preview'>
            {cameraId ? (
              <CameraPreview key={cameraId} cameraId={cameraId} overlay={showGuide && <CalibrationOverlay />} />
            ) : (
              <span role='status'>
                {loadError || (cameraIds ? 'No configured camera is connected.' : 'Loading station cameras…')}
              </span>
            )}
          </div>
          {cameraId ? (
            <label className='calibration-guide-toggle'>
              <input type='checkbox' checked={showGuide} onChange={(event) => setShowGuide(event.target.checked)} />
              Show calibration guide
            </label>
          ) : null}
          {views.length < 2 && (cameraIds || loadError) && <Link to='/cameras'>Open Cameras</Link>}
        </section>

        <section className='card neutral-instructions'>
          <h3>Your personal neutral baseline</h3>
          <p>Once recording begins, the first 10 seconds establish your personal neutral baseline. Hold the position you practice here during those 10 seconds.</p>
          <ul>
            <li>Sit naturally upright and face forward.</li>
            <li>Keep your shoulders relaxed and level. Avoid shrugging or lifting either shoulder.</li>
            <li>Keep your trunk upright without leaning forward, backward, or to either side.</li>
            <li>Stay still enough for the cameras to capture a stable starting position.</li>
          </ul>
          <p>The system measures later changes from this starting position. Leaning or shrugging during the baseline can make feedback less accurate for the rest of the session.</p>
          <details>
            <summary>How is this used?</summary>
            <p>The Side view tracks neck flexion and extension from the starting angle of your head relative to your trunk. The Rear view compares each shoulder’s height and your sideways trunk lean with their starting positions.</p>
            <p>Some RULA-derived categories use absolute angles, such as how far forward your trunk tilts from vertical. The neutral period gives the system a personal reference for detecting changes.</p>
          </details>
        </section>
      </div>
      <Link className='button primary' to='/new'>Start New Session</Link>
    </>
  )
}
