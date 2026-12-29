from fake_claude import FakeClaude
from test_actions import Harness


class Portuguese(FakeClaude):
    runner = "Nuvem"
    automatic = True

    def render(self):
        s = super().render().replace('button "Runs on: Cloud"', 'button "Executado em: ' + self.runner + '"')
        if self.env == "Default":
            s = s.replace('button "Environment: Default"', 'button "Pasta: Começar do zero"')
        else:
            s = s.replace('- button "Executado em: Nuvem" [ref=runs]', '')
        return (s.replace('button "Environment: ', 'button "Ambiente: ')
                .replace('button "Model: ', 'button "Modelo: ')
                .replace('menuitem "Environments"', 'menuitem "Ambientes"')
                .replace('Default , environment settings" [ref=', 'Automático , environment settings" '
                         + ('[checked] ' if self.automatic and self.env == 'Default' else '') + '[ref=')
                .replace(' , environment settings', ' , configurações de ambiente, seta para a direita')
                .replace('button "Send"', 'button "Enviar"'))


class Localized(Harness):
    def test_failed_session_with_extra_rows_before_archive_menu(self):
        class ErrorRow(Portuguese):
            def render(self):
                return super().render().replace('- button "More options for ', '- generic: status\n' * 11
                                                + '- button "Mais opções para ')
        self.web = ErrorRow()
        created = self.created()
        self.assertEqual(self.run_action("destroy", **self.ids(created))["reason"], "archived")
        self.assertEqual(self.web.archive_clicks, 1)

    def test_archive_cannot_use_menu_from_another_list_item(self):
        class WrongRow(Portuguese):
            def render(self):
                return (super().render().replace('- link "Fleet ', '    - link "Fleet ')
                        .replace('- button "More options for ', '  - generic:\n    - button "More options for '))
        self.web = WrongRow()
        created = self.created()
        self.assertEqual(self.run_action("destroy", **self.ids(created))["reason"], "ui_unexpected")
        self.assertEqual(self.web.archive_clicks, 0)

    def test_missing_image_does_not_send(self):
        self.web = Portuguese()
        self.web.envs = ["Default", "Other image"]
        self.assertEqual(self.run_action("create")["reason"], "environment_not_listed")
        self.assertEqual(self.web.sends, 0)

    def test_limit_before_create(self):
        self.web = Limited()
        self.web.limited = True
        reply = self.run_action("create")
        self.assertEqual((reply["status"], reply["reason"]), ("blocked", "weekly_limit_reached"))
        self.assertEqual((self.web.sends, self.web.env), (0, "Default"))

    def test_limit_after_session_creation_blocks_bootstrap(self):
        self.web = Limited()
        self.web.after = 1
        self.web.respond = False
        session = self.created()
        reply = self.run_action("bootstrap", **self.ids(session, port=19000))
        self.assertEqual((reply["status"], reply["reason"]), ("blocked", "weekly_limit_reached"))
        closed = self.run_action("destroy", **self.ids(session, port=19000))
        self.assertEqual(closed["reason"], "archived")
        self.assertEqual(self.web.archive_clicks, 1)
        self.assertEqual(self.web.sends, 1)

    def test_limit_after_bootstrap_click_preserves_uncertainty(self):
        self.web = Limited()
        session = self.created()
        self.web.after = 2
        self.web.respond = False
        for _ in range(2):
            reply = self.run_action("bootstrap", **self.ids(session, port=19000))
            self.assertEqual((reply["status"], reply["reason"]), ("uncertain", "weekly_limit_reached"))
        self.assertEqual(self.web.sends, 2)

    def test_old_warning_is_not_a_current_limit(self):
        self.web = Limited()
        self.created()
        self.assertEqual(self.web.sends, 1)

    def test_checked_default_under_start_from_scratch(self):
        class DefaultFolder(Portuguese):
            def render(self):
                return super().render().replace('menuitemradio "Automático ,', 'menuitemradio "Default ,')
        self.web = DefaultFolder()
        self.created()
        self.assertEqual((self.web.env, self.web.sends), ("Default", 1))
        self.assertTrue(self.web.tab_closed)

    def test_scratch_default_disappears_on_restore(self):
        class ChangingMenu(Portuguese):
            def render(self):
                page = super().render()
                if self.env == "Default":
                    return page.replace('menuitemradio "Automático ,', 'menuitemradio "Default ,')
                return page
        self.web = ChangingMenu()
        self.created()
        self.assertEqual((self.web.env, self.web.sends), ("Default", 1))
        self.assertTrue(self.web.tab_closed)

    def test_quota_after_typing_prevents_click(self):
        class LateLimit(Limited):
            limit_at = 0

            def _browser_type(self, target, text):
                self.limited = self.sends >= self.limit_at
                return super()._browser_type(target, text)
        self.web = LateLimit()
        self.assertEqual(self.run_action("create")["reason"], "weekly_limit_reached")
        self.assertEqual(self.web.sends, 0)
        self.web = LateLimit()
        self.web.limit_at = 1
        session = self.created()
        reply = self.run_action("bootstrap", **self.ids(session, port=19000))
        self.assertEqual((reply["status"], reply["reason"]), ("blocked", "weekly_limit_reached"))
        self.assertEqual(self.web.sends, 1)

    def test_select_and_restore_automatic(self):
        self.web = Portuguese()
        self.created()
        self.assertEqual(self.web.sends, 1)
        self.assertEqual((self.web.env, self.web.model), ("Default", "Sonnet 5.5"))

    def test_no_local_runner(self):
        self.web = Portuguese()
        self.web.runner = "Local"
        self.assertEqual(self.run_action("create")["reason"], "cloud_runner_unavailable")
        self.assertEqual(self.web.sends, 0)

    def test_refuse_folder_without_checked_automatic(self):
        self.web = Portuguese()
        self.web.automatic = False
        self.assertEqual(self.run_action("create")["reason"], "selection_unconfirmed")
        self.assertEqual(self.web.sends, 0)


class Limited(Portuguese):
    limited = False
    after = 99

    def render(self):
        page = super().render() + '\n- generic [ref=e378]: Limite semanal atingido'
        if self.limited or self.sends >= self.after:
            page += ('\n- button "Uso: Semanal · todos os modelos: 100% e Reinicia seg., 09:00" [ref=e166]'
                     '\n- button "Obter mais uso" [ref=e383]')
        return page
