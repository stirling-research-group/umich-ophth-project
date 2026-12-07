import { useState } from 'react'

export default function PreviewFrame({ src, alt, onError, overlay, className = '' }) {
  const [aspectRatio, setAspectRatio] = useState(null)

  function readFrameSize({ currentTarget: image }) {
    if (image.naturalWidth && image.naturalHeight) {
      setAspectRatio(image.naturalWidth / image.naturalHeight)
    }
  }

  return (
    <div className={`preview-frame ${className}`.trimEnd()}>
      <img src={src} alt={alt} onLoad={readFrameSize} onError={onError} />
      {overlay && aspectRatio && (
        <div className='preview-overlay-viewport' aria-hidden='true'>
          <div className='preview-overlay-content' style={{ '--frame-ratio': aspectRatio }}>
            {overlay}
          </div>
        </div>
      )}
    </div>
  )
}
