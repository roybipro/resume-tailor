import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import App from './App'

describe('App', () => {
  it('renders the product name', () => {
    expect(renderToStaticMarkup(createElement(App))).toContain('Resume Tailor')
  })
})
