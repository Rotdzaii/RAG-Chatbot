import { useEffect, useRef } from 'react'
import { gsap } from 'gsap'

const BAR_COUNT = 38
const RESTING_HEIGHT = 0.12
const SAMPLE_INTERVAL_SECONDS = 0.05

export function SpeechWaveform({ capturing }: { capturing: boolean }) {
  const waveformRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const waveform = waveformRef.current
    const media = navigator.mediaDevices
    if (!capturing || !waveform || !media?.getUserMedia || !window.AudioContext ||
      window.matchMedia('(prefers-reduced-motion: reduce)').matches) return

    const bars = [...waveform.children]
    const levels = bars.map(() => RESTING_HEIGHT)
    const samples = new Uint8Array(1024)
    let stream: MediaStream | undefined
    let audioContext: AudioContext | undefined
    let analyser: AnalyserNode | undefined
    let lastSample = 0
    let disposed = false
    let animateBars: ReturnType<typeof gsap.quickTo>[] = []

    const context = gsap.context(() => {
      gsap.set(bars, { scaleY: RESTING_HEIGHT })
      animateBars = bars.map(bar => gsap.quickTo(bar, 'scaleY', { duration: 0.16, ease: 'power2.out' }))
    }, waveform)

    function sample(time: number) {
      if (!analyser || time - lastSample < SAMPLE_INTERVAL_SECONDS) return
      lastSample = time
      analyser.getByteTimeDomainData(samples)

      let power = 0
      for (const value of samples) power += ((value - 128) / 128) ** 2
      const rms = Math.sqrt(power / samples.length)
      levels.shift()
      levels.push(Math.min(1, RESTING_HEIGHT + rms * 4))
      animateBars.forEach((animate, index) => { animate(levels[index]) })
    }

    function releaseAudio() {
      gsap.ticker.remove(sample)
      stream?.getTracks().forEach(track => track.stop())
      stream = undefined
      if (audioContext && audioContext.state !== 'closed') void audioContext.close().catch(() => {})
      audioContext = undefined
    }

    async function attachMeter() {
      const input = await media.getUserMedia({ audio: true })
      if (disposed) {
        input.getTracks().forEach(track => track.stop())
        return
      }

      stream = input
      audioContext = new AudioContext()
      analyser = audioContext.createAnalyser()
      analyser.fftSize = samples.length
      audioContext.createMediaStreamSource(stream).connect(analyser)
      await audioContext.resume()
      if (!disposed) gsap.ticker.add(sample)
    }

    // The meter is optional. Web Speech can still transcribe on its own.
    void attachMeter().catch(releaseAudio)
    return () => {
      disposed = true
      releaseAudio()
      context.revert()
    }
  }, [capturing])

  return (
    <div className="speech-waveform" ref={waveformRef} aria-hidden="true">
      {Array.from({ length: BAR_COUNT }, (_, index) => <span key={index} />)}
    </div>
  )
}
