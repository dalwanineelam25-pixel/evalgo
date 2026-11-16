// Get skill (UX §5.3, §13.4; tracker I3): the same Agent Skill for Claude Code and Cursor, as a
// file to save, plus the `evalgo init` command that installs it from the developer's checkout.
import { useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Download } from "lucide-react";
import { toast } from "sonner";
import { errorText } from "@/api/queries";
import { skillQuery } from "@/api/understand";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";

const ASSISTANTS = [{ key: "claude-code", label: "Claude Code" }, { key: "cursor", label: "Cursor" }] as const;

export function SkillLink({ size = "sm" }: { size?: "sm" | "default" }) {
  const qc = useQueryClient();
  const get = async (assistant: "claude-code" | "cursor", copyCommand: boolean) => {
    try {
      const s = await qc.fetchQuery(skillQuery(assistant));
      if (copyCommand) {
        await navigator.clipboard.writeText(s.command);
        toast.success(`Copied · ${s.command}`);
        return;
      }
      const url = URL.createObjectURL(new Blob([s.content], { type: "text/markdown" }));
      const a = Object.assign(document.createElement("a"), { href: url, download: "SKILL.md" });
      a.click();
      URL.revokeObjectURL(url);
      toast.success(`Save as ${s.install_path}`);
    } catch (e) {
      toast.error(errorText(e));
    }
  };
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size={size}><Download /> Get skill <ChevronDown /></Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {ASSISTANTS.map((a) => (
          <DropdownMenuItem key={a.key} onSelect={() => get(a.key, false)}>SKILL.md for {a.label}</DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuLabel className="text-xs text-muted-foreground">From your checkout</DropdownMenuLabel>
        {ASSISTANTS.map((a) => (
          <DropdownMenuItem key={a.key} onSelect={() => get(a.key, true)} className="font-mono text-xs">evalgo init --assistant {a.key}</DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
