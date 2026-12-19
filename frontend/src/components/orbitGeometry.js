export function spherePoint(index, count) {
  // Use the midpoint of each equal-height band to keep workers away from the poles.
  const vertical = 1 - 2 * ((index + 0.5) / Math.max(count, 1))
  const radius = Math.sqrt(Math.max(0, 1 - vertical * vertical))
  // The golden angle spreads successive workers around the vertical axis.
  const angle = Math.PI * (3 - Math.sqrt(5)) * index
  return [Math.cos(angle) * radius, vertical, Math.sin(angle) * radius]
}

function rotatePoint([x, y, z], rotationX, rotationY) {
  const cosY = Math.cos(rotationY)
  const sinY = Math.sin(rotationY)
  const turnedX = x * cosY + z * sinY
  const turnedZ = -x * sinY + z * cosY
  return [turnedX, y * Math.cos(rotationX) - turnedZ * Math.sin(rotationX), y * Math.sin(rotationX) + turnedZ * Math.cos(rotationX)]
}

export function projectOrbitPoint(point, rotation, radius, zoom, centerX, centerY) {
  const [x, y, depth] = rotatePoint(point, rotation.x, rotation.y)
  // Points facing the viewer have larger depth and a larger perspective scale.
  const perspective = (radius * zoom) / (1.9 - depth * 0.2)
  return { x: centerX + x * perspective, y: centerY + y * perspective, depth }
}
