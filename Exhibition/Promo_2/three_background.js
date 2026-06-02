// Three.js Scene Setup
const canvas = document.querySelector('#webgl')
const scene = new THREE.Scene()

// Camera
const camera = new THREE.PerspectiveCamera(75, window.innerWidth / window.innerHeight, 0.1, 100)
camera.position.z = 3

// Renderer
const renderer = new THREE.WebGLRenderer({
    canvas: canvas,
    alpha: true // Transparent background
})
renderer.setSize(window.innerWidth, window.innerHeight)
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))

// Objects
const geometry = new THREE.BufferGeometry()
const particlesCount = 2000
const posArray = new Float32Array(particlesCount * 3)

for (let i = 0; i < particlesCount * 3; i++) {
    posArray[i] = (Math.random() - 0.5) * 10 // Spread particles
}

geometry.setAttribute('position', new THREE.BufferAttribute(posArray, 3))

// Material
const material = new THREE.PointsMaterial({
    size: 0.02,
    color: 0x64ffda, // Cyan accent
    transparent: true,
    opacity: 0.8
})

// Mesh
const particlesMesh = new THREE.Points(geometry, material)
scene.add(particlesMesh)

// Mouse Interaction
let mouseX = 0
let mouseY = 0

document.addEventListener('mousemove', (event) => {
    mouseX = event.clientX / window.innerWidth - 0.5
    mouseY = event.clientY / window.innerHeight - 0.5
})

// Animation Loop
const clock = new THREE.Clock()

const tick = () => {
    const elapsedTime = clock.getElapsedTime()

    // Rotate entire system slowly
    particlesMesh.rotation.y = elapsedTime * 0.05
    particlesMesh.rotation.x = elapsedTime * 0.02

    // Parallax effect based on mouse
    // Smooth interpolation
    particlesMesh.rotation.y += (mouseX * 0.5 - particlesMesh.rotation.y) * 0.05
    particlesMesh.rotation.x += (mouseY * 0.5 - particlesMesh.rotation.x) * 0.05

    // Wave effect
    // We would need a custom shader for complex waves, but let's keep it performant
    // Just simple rotation for "Enterprise" feel is cleaner than chaotic motion

    renderer.render(scene, camera)
    window.requestAnimationFrame(tick)
}

tick()

// Resize handling
window.addEventListener('resize', () => {
    camera.aspect = window.innerWidth / window.innerHeight
    camera.updateProjectionMatrix()
    renderer.setSize(window.innerWidth, window.innerHeight)
})
