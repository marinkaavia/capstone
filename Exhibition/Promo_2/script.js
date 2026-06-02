// Scene Management
const scenes = document.querySelectorAll('.scene')
const timelineBar = document.querySelector('.timeline-bar')
const indicator = document.querySelector('.slide-indicator')
const SCENE_DURATION = 7; // 7 seconds per scene for more time to read
const TOTAL_SCENES = scenes.length;

let currentSceneIndex = 0

// Apply background images from data-bg
scenes.forEach(scene => {
    const url = scene.getAttribute('data-bg')
    scene.querySelector('.bg-layer').style.backgroundImage = `url('${url}')`
})

function animateScene(index) {
    const activeScene = scenes[index]

    // Reset all
    scenes.forEach(s => {
        s.classList.remove('active')
        gsap.set(s.querySelectorAll('.animate-title, .animate-desc, .animate-list, .animate-stats, .animate-badge, .animate-badges, .animate-team'), { opacity: 0, y: 40 })
    })

    activeScene.classList.add('active')

    // Build GSAP timeline
    const tl = gsap.timeline()

    // Badge (if exists)
    const badge = activeScene.querySelector('.animate-badge')
    if (badge) {
        tl.to(badge, { y: 0, opacity: 1, duration: 0.6, ease: "power3.out" }, 0.2)
    }

    // Title
    tl.to(activeScene.querySelector('.animate-title'), {
        y: 0,
        opacity: 1,
        duration: 0.8,
        ease: "power3.out"
    }, 0.3)

    // Description
    const desc = activeScene.querySelector('.animate-desc')
    if (desc) {
        tl.to(desc, { y: 0, opacity: 1, duration: 0.8, ease: "power3.out" }, "-=0.5")
    }

    // List / Stats / Badges
    const animatables = activeScene.querySelectorAll('.animate-list, .animate-stats, .animate-badges, .animate-team')
    animatables.forEach((el, i) => {
        tl.to(el, { y: 0, opacity: 1, duration: 0.8, ease: "power3.out" }, "-=0.4")
    })

    // Update indicator
    const num = String(index + 1).padStart(2, '0')
    const total = String(TOTAL_SCENES).padStart(2, '0')
    indicator.textContent = `${num} / ${total}`

    // Progress bar
    gsap.fromTo(timelineBar,
        { width: "0%" },
        {
            width: "100%",
            duration: SCENE_DURATION,
            ease: "linear",
            onComplete: nextScene
        }
    )
}

function nextScene() {
    currentSceneIndex = (currentSceneIndex + 1) % TOTAL_SCENES
    animateScene(currentSceneIndex)
}

// Start
animateScene(0)
