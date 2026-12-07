import { useEffect, useLayoutEffect, useRef } from 'react'
import type { PropsWithChildren } from 'react'
import { gsap } from 'gsap'
import vluLogo from '../assets/vlu-logo.svg'
import './auth.css'

type RecoveryLayoutProps = PropsWithChildren<{ title: string; intro: string }>

export function PasswordRecoveryLayout({ title, intro, children }: RecoveryLayoutProps) {
  const content = useRef<HTMLDivElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)

  useLayoutEffect(() => {
    const target = content.current
    if (!target || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    const context = gsap.context(() => {
      gsap.fromTo(target, { opacity: 0, y: 8 }, {
        opacity: 1, y: 0, duration: 0.2, ease: 'power1.out', clearProps: 'opacity,transform',
      })
    }, target)
    return () => context.revert()
  }, [])

  useEffect(() => {
    heading.current?.focus({ preventScroll: true })
  }, [title])

  return (
    <main className="login-page password-recovery" lang="vi">
      <section className="login-panel" aria-labelledby="recovery-heading">
        <div className="login-panel__inner" ref={content}>
          <img className="login-logo" src={vluLogo} alt="Đại học Văn Lang" width={154} height={47} />
          <header className="login-intro">
            <h1 id="recovery-heading" ref={heading} tabIndex={-1}>{title}</h1>
            <p>{intro}</p>
          </header>
          {children}
        </div>
      </section>
    </main>
  )
}
