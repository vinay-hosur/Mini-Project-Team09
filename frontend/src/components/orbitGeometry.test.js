import assert from 'node:assert/strict'
import test from 'node:test'
import { projectOrbitPoint, spherePoint } from './orbitGeometry.js'

test('places workers at distinct heights on the unit sphere', () => {
  const points = Array.from({ length: 5 }, (_, index) => spherePoint(index, 5))
  assert.equal(new Set(points.map(([, height]) => height)).size, points.length)
  for (const point of points) {
    assert.ok(Math.abs(Math.hypot(...point) - 1) < 1e-12)
    assert.ok(Math.abs(point[1]) < 1)
  }
})

test('projects the sphere center to the canvas center', () => {
  const rotation = { x: 0.4, y: -0.6 }
  assert.deepEqual(projectOrbitPoint([0, 0, 0], rotation, 100, 1.5, 230, 180), {
    x: 230, y: 180, depth: 0,
  })
})

test('projects a closer point farther from the center at equal world offset', () => {
  const rotation = { x: 0, y: 0 }
  const near = projectOrbitPoint([0.6, 0, 0.8], rotation, 100, 1, 0, 0)
  const far = projectOrbitPoint([0.6, 0, -0.8], rotation, 100, 1, 0, 0)
  assert.ok(near.x > far.x)
  assert.ok(near.depth > far.depth)
})

test('applies a quarter turn about the vertical axis before perspective', () => {
  const projected = projectOrbitPoint([1, 0, 0], { x: 0, y: Math.PI / 2 }, 100, 1, 0, 0)
  assert.ok(Math.abs(projected.x) < 1e-12)
  assert.equal(projected.y, 0)
  assert.equal(projected.depth, -1)
})
