{
	description = "SovranOS — Docker-free, reproducible Bitcoin & self-hosting OS built on NixOS";

	inputs = {
		nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
		nixvim.url = "github:nix-community/nixvim";
		btc-clients.url = "github:emmanuelrosa/btc-clients-nix";
		nixpkgs-stable.url = "github:nixos/nixpkgs/nixos-26.05";
		sovran-bitcoin.url = "github:sovransystems/Sovran_Bitcoin";
	};

	outputs = inputs@{ self, nixpkgs, nixvim, btc-clients, nixpkgs-stable, sovran-bitcoin, ... }:

	let
		overlay-stable = final: prev: {
			stable = import nixpkgs-stable {
				system = prev.stdenv.hostPlatform.system;
				config.allowUnfree = true;
			};
		};
	in
	{
		nixosConfigurations.nixos = nixpkgs.lib.nixosSystem {
			modules = [
				{ nixpkgs.hostPlatform = "x86_64-linux"; }
				self.nixosModules.SovranOS
				./hardware-configuration.nix
				./role-state.nix
				./custom.nix
			];
		};

		nixosConfigurations.sovran_systemsos-iso = nixpkgs.lib.nixosSystem {
			modules = [
				{ nixpkgs.hostPlatform = "x86_64-linux"; nixpkgs.overlays = [ overlay-stable ]; }
				./iso/common.nix
				sovran-bitcoin.nixosModules.default
				nixvim.nixosModules.nixvim
			];
		};

		# New canonical ISO attribute name (shares the exact derivation above).
		nixosConfigurations.sovranos-iso = self.nixosConfigurations.sovran_systemsos-iso;

		nixosModules.SovranOS = { pkgs, lib, config, ... }: {
			imports = [
				({ config, pkgs, ... }: {
					nixpkgs.overlays = [
						overlay-stable
					];
				})
				./configuration.nix
				sovran-bitcoin.nixosModules.default
				./modules/sovran-bitcoin-integration.nix
				nixvim.nixosModules.nixvim
			];
			config = {
				environment.systemPackages = with pkgs; [
					btc-clients.packages.${pkgs.stdenv.hostPlatform.system}.bisq
					btc-clients.packages.${pkgs.stdenv.hostPlatform.system}.bisq2
					btc-clients.packages.${pkgs.stdenv.hostPlatform.system}.sparrow
				];
			};
		};

		# Legacy module alias so already-deployed /etc/nixos/flake.nix files
		# importing `Sovran_Systems.nixosModules.Sovran_SystemsOS` keep upgrading seamlessly.
		nixosModules.Sovran_SystemsOS = self.nixosModules.SovranOS;
	};
}
