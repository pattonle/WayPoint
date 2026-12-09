"""
Shared Discord UI helpers for interactive (button-driven) command responses.
"""
import discord


class OwnedView(discord.ui.View):
    """A button view that only responds to the member who opened it."""

    def __init__(self, owner_id, *, timeout=600):
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        # Latest interaction that showed this view; used to disable buttons when the view expires.
        self.interaction = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "These buttons belong to someone else — run the command yourself to get your own.",
                ephemeral=True,
            )
            return False
        self.interaction = interaction
        return True

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.interaction is not None:
            try:
                await self.interaction.edit_original_response(view=self)
            except discord.HTTPException:
                pass
