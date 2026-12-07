export function viewName(view) {
  return view === 'side' ? 'Side' : view === 'rear' ? 'Rear' : view
}

export default function CameraViewSwitch({ views, value, onChange, label }) {
  if (!value) return null
  if (views.length === 1) return <span className='muted small'>{viewName(value)} view</span>

  return (
    <div className='frame-view-switch' role='group' aria-label={label}>
      {views.map((view) => (
        <button type='button' key={view} aria-pressed={value === view} onClick={() => onChange(view)}>
          {viewName(view)}
        </button>
      ))}
    </div>
  )
}
