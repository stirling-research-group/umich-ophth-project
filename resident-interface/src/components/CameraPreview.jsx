import { useEffect, useState } from 'react'
import { stationFetch } from '../stationApi'
import PreviewFrame from './PreviewFrame'

const HEADER_SEPARATOR = new TextEncoder().encode('\r\n\r\n')

function findBytes(haystack, needle, fromIndex = 0) {
  for (let index = fromIndex; index <= haystack.length - needle.length; index += 1) {
    let matches = true
    for (let offset = 0; offset < needle.length; offset += 1) {
      if (haystack[index + offset] !== needle[offset]) {
        matches = false
        break
      }
    }
    if (matches) return index
  }
  return -1
}

function appendBytes(left, right) {
  const result = new Uint8Array(left.length + right.length)
  result.set(left)
  result.set(right, left.length)
  return result
}

export default function CameraPreview({ cameraId, onFailureChange, overlay }) {
  const [frameUrl, setFrameUrl] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    let reader
    let lastUrl = ''
    let disposed = false

    const receiveFrames = async () => {
      setFrameUrl('')
      setError('')
      onFailureChange?.(false)

      try {
        const response = await stationFetch(
          `/cameras/${encodeURIComponent(cameraId)}/preview`,
          { signal: controller.signal },
        )
        if (!response.ok) {
          let message = 'Camera preview could not be started.'
          try {
            const payload = await response.json()
            message = payload.detail || message
          } catch {
            // Keep the readable fallback when the service has no JSON error body.
          }
          throw new Error(message)
        }

        const contentType = response.headers.get('content-type') || ''
        const boundaryMatch = contentType.match(/boundary="?([^";]+)"?/i)
        if (!boundaryMatch || !response.body) {
          throw new Error('The station service returned an invalid preview stream.')
        }

        const boundary = new TextEncoder().encode(`--${boundaryMatch[1]}`)
        const readerStream = response.body.getReader()
        reader = readerStream
        let buffer = new Uint8Array(0)
        let receivedFrame = false

        while (true) {
          const { value, done } = await readerStream.read()
          if (done) break
          buffer = appendBytes(buffer, value)

          while (true) {
            const boundaryIndex = findBytes(buffer, boundary)
            if (boundaryIndex < 0) break
            const headerEnd = findBytes(buffer, HEADER_SEPARATOR, boundaryIndex + boundary.length)
            if (headerEnd < 0) break
            const nextBoundary = findBytes(buffer, boundary, headerEnd + HEADER_SEPARATOR.length)
            if (nextBoundary < 0) break

            let frameEnd = nextBoundary
            if (buffer[frameEnd - 2] === 13 && buffer[frameEnd - 1] === 10) {
              frameEnd -= 2
            }
            const frameStart = headerEnd + HEADER_SEPARATOR.length
            if (frameEnd > frameStart) {
              const nextUrl = URL.createObjectURL(
                new Blob([buffer.slice(frameStart, frameEnd)], { type: 'image/jpeg' }),
              )
              if (!disposed) {
                setFrameUrl(nextUrl)
                if (lastUrl) URL.revokeObjectURL(lastUrl)
                lastUrl = nextUrl
                if (!receivedFrame) {
                  receivedFrame = true
                  onFailureChange?.(false)
                }
              } else {
                URL.revokeObjectURL(nextUrl)
              }
            }
            buffer = buffer.slice(nextBoundary)
          }
        }

        if (!controller.signal.aborted) {
          throw new Error(
            receivedFrame
              ? 'Camera preview ended. The camera may have disconnected.'
              : 'No frames were received from this camera.',
          )
        }
      } catch (previewError) {
        if (!controller.signal.aborted && !disposed) {
          setError(previewError.message || 'Camera preview is unavailable.')
          onFailureChange?.(true)
        }
      }
    }

    receiveFrames()

    return () => {
      disposed = true
      controller.abort()
      if (reader) reader.cancel().catch(() => {})
      if (lastUrl) URL.revokeObjectURL(lastUrl)
    }
  }, [cameraId, onFailureChange])

  if (error) return <span>{error}</span>
  if (!frameUrl) return <span>Connecting to camera preview...</span>

  return (
    <PreviewFrame
      src={frameUrl}
      alt={`Live preview from camera ${cameraId}`}
      onError={() => {
        setError('Camera preview frame could not be displayed.')
        onFailureChange?.(true)
      }}
      overlay={overlay}
    />
  )
}
