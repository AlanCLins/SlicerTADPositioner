# TAD Positioner

[English](README.md) | Português

Extensão do 3D Slicer para mover mini-implantes (mini-implants, TADs) e outros objetos 3D (STL, PLY, OBJ) sobre tomografias. Os objetos podem ser, por exemplo, um botão para mostrar ao cirurgião onde colar ou um guia.

Testada no 3D Slicer 5.12.3 (macOS).

![TAD Positioner no 3D Slicer](Screenshots/1.png)

## Módulos

- **TAD Positioner** (Orthodontics): move mini-implantes (TADs) e outros objetos 3D com controles na vista 3D (círculos para girar, setas para mover) e nos cortes (ponto para arrastar, círculo para girar, Shift + clique), mede distâncias e salva o planejamento sem a tomografia.

## Instalar

1. No Slicer, abra **Edit > Application Settings > Modules**.
2. Em **Additional module paths**, adicione a pasta `modulo3dslicerminimp/TADPositioner` (a que contém o arquivo `TADPositioner.py`).
3. Reinicie o Slicer.
4. O módulo aparece em **Orthodontics > TAD Positioner**.

Neste computador, o módulo é carregado pelo arquivo `~/.slicerrc.py`, que o Slicer executa ao abrir. Se a pasta `modulo3dslicerminimp` mudar de lugar, atualize o caminho nesse arquivo. Para desinstalar, apague o arquivo.

## Objetos

- **Adicionar STL...** aceita STL, PLY e OBJ, inclusive vários de uma vez. A janela abre na última pasta usada.
- O objeto entra **na posição gravada no arquivo**. Se ficar longe, use **Trazer para o centro do corte**, que o leva ao meio do corte axial.
- A lista mostra **todos os objetos da cena**, inclusive os carregados pelo Add Data ou arrastados do Finder. O nome é o do arquivo.
- O objeto selecionado na lista é o que se move.
- **Travado:** objeto travado não mostra controles e não se move. Os que entram na cena sem passar pelo botão **Adicionar STL...** (Add Data, arrastados do Finder ou que já estavam lá) chegam travados; desmarque para mover.
- O módulo não muda a cor dos objetos. O selecionado tem o contorno mais grosso nos cortes.
- **Remover** pede confirmação e não apaga o arquivo original.

## Mover

### Vista 3D

| Controle | O que faz |
| --- | --- |
| Círculos | Giram o objeto em cada um dos três planos |
| Seta maior | Move o objeto |
| Seta menor | Move só as linhas (o centro do giro) |

Um dos eixos (azul) segue o longo eixo do objeto.

### Cortes

| Controle | O que faz |
| --- | --- |
| Ponto central | Arrastar move o objeto no plano do corte |
| Círculo azul | Arrastar gira o objeto no plano do corte |
| Shift + clique | Leva o objeto até o ponto clicado, sem mudar a angulação; o centro do giro cai no ponto |

### Em qualquer vista

- **Option** (Mac) ou **Alt** (Windows) deixa o movimento mais lento.
- Clicar em outro objeto destravado o seleciona.
- O botão **Ajustar** desligado impede qualquer movimento.

## Cortes, medidas e planejamento

- **Cortes:** mostrar ou ocultar os objetos nos cortes; escolher se os cortes acompanham o objeto, alinham ao longo eixo ou ficam parados.
- **Medidas:** clique em dois pontos para medir uma distância.
- **Salvar planejamento:** grava os objetos, as posições, os nomes e as travas em uma pasta, sem a tomografia. A janela sugere uma subpasta da tomografia com data e hora (por exemplo `Planejamento 2026-11-21 14h30`); se não for possível, abre na última pasta usada.
- **Retomar:** abra a tomografia e arraste o arquivo `planejamento.mrml` da pasta para o Slicer.

## Testes

No Slicer, com o módulo aberto, expanda **Reload & Test** (requer o modo de desenvolvedor) e clique em **Reload and Test**.

## Aviso

Ferramenta de apoio ao planejamento. Não substitui a conferência do profissional e não é um dispositivo médico aprovado.

## Idioma

O painel segue o idioma do Slicer (Edit > Application Settings > Internationalization). Se a internacionalização estiver desligada, segue os idiomas preferidos do sistema: num computador em português, aparece em português.

Para atualizar a tradução depois de mudar textos do módulo, rode `python3 Utilities/update_translations.py`.

## Autoria e licença

Alan Camara Lins (Brasil) – Instagram [@alancamaralins](https://www.instagram.com/alancamaralins/). Licença MIT (arquivo `LICENSE.txt`).
