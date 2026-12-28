// O OpenCode cria uma instância por pasta, mesmo quando o T3 partilha o servidor.
import { execFile } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

const adapter = fileURLToPath(new URL('./workspace_adapter.py', import.meta.url))
export default {
  id: 'agent-home.skills',
  async setup(ctx) {
    const { directory } = ctx.location
    const { HOME, PATH, LANG, AGENT_HOME_DIR } = process.env
    const { stdout } = await promisify(execFile)('python3', ['-IB', adapter, 'opencode', directory], {
      env: { HOME, PATH, LANG, AGENT_HOME_DIR }, timeout: 10000, maxBuffer: 8 * 1024 * 1024
    })
    const skills = JSON.parse(stdout)
    await ctx.skill.transform(editor => {
      for (const skill of skills) if (!editor.get(skill.id)) editor.add(skill)
    })
  }
}
