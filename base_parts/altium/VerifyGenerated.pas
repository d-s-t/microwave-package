{ Open the generated boards and report what is actually inside them.

  Written because the generator reported success while the saved
  document appeared empty. The generator measures the board it holds in
  memory; this measures the files on disk, which is the only thing that
  matters to anyone opening them afterwards.

  That first "empty" document turned out to be neither empty nor broken:
  the boards are centred on the origin, so they sit at negative
  coordinates and a freshly opened document shows blank space until the
  view is fitted.

  Supports N-port boards (port_count in 2, 6, 8): reads port_count and
  no_chip from params.txt, counts placed connector components (J1..JN)
  and their distinct designators and nets, and flags a mismatch in
  package_ports_ok / ok.

  Note: Pascal block comments do not nest.
}

Const
    Dir       = '<ALTIUM_DIR>\generated\';
    ParamPath = '<ALTIUM_DIR>\params.txt';
    OutPath   = '<ALTIUM_DIR>\verify_report.txt';

Var
    Rpt   : TStringList;
    AllOk : Boolean;

Procedure Say(S : String);
Begin
    Rpt.Add(S);
    Rpt.SaveToFile(OutPath);
End;

Function ParamOf(P : TStringList; Name : String; Default : Double) : Double;
Var
    V : String;
Begin
    V := P.Values[Name];
    If V = '' Then Result := Default Else Result := StrToFloat(V);
End;

Procedure AddUnique(List : TStringList; Value : String);
Var
    V : String;
Begin
    V := Trim(Value);
    If (V <> '') And (List.IndexOf(V) < 0) Then
        List.Add(V);
End;

Function JoinList(List : TStringList) : String;
Var
    i : Integer;
Begin
    Result := '';
    For i := 0 To List.Count - 1 Do
    Begin
        If i > 0 Then Result := Result + ',';
        Result := Result + List[i];
    End;
End;

Procedure CheckOne(FileName : String; Tag : String; ExpectedPorts : Integer);
Var
    Doc     : IServerDocument;
    Board   : IPCB_Board;
    It      : IPCB_BoardIterator;
    Prim    : IPCB_Primitive;
    Comp    : IPCB_Component;
    Desigs  : TStringList;
    Nets    : TStringList;
    NetName : String;
    nTrack, nVia, nPad, nRegion, nComp, nOther : Integer;
Begin
    { Close any copy already open before reading from disk. Without
      this, Altium hands back the document it already has in memory and
      GetCurrentPCBBoard may return a stale one from an earlier run --
      which is exactly how a correct 62-via board once read back as the
      previous run's single track. }
    Try
        Doc := Client.GetDocumentByPath(Dir + FileName);
        If Doc <> Nil Then Client.CloseDocument(Doc);
    Except
    End;

    Doc := Client.OpenDocument('PCB', Dir + FileName);
    If Doc = Nil Then
    Begin
        Say(Tag + '=COULD_NOT_OPEN');
        AllOk := False;
        Exit;
    End;
    Client.ShowDocument(Doc);
    Board := PCBServer.GetCurrentPCBBoard;
    If Board = Nil Then
    Begin
        Say(Tag + '=NO_BOARD');
        AllOk := False;
        Exit;
    End;

    Try
        Say(Tag + '_width_mm='  + FloatToStr(CoordToMMs(Board.BoardOutline.BoundingRectangle.Right - Board.BoardOutline.BoundingRectangle.Left)));
        Say(Tag + '_height_mm=' + FloatToStr(CoordToMMs(Board.BoardOutline.BoundingRectangle.Top - Board.BoardOutline.BoundingRectangle.Bottom)));
    Except
        Say(Tag + '_outline=unreadable');
    End;

    Desigs := TStringList.Create;
    Nets   := TStringList.Create;
    nTrack := 0; nVia := 0; nPad := 0; nRegion := 0; nComp := 0; nOther := 0;
    It := Board.BoardIterator_Create;
    It.AddFilter_ObjectSet(AllObjects);
    It.AddFilter_LayerSet(AllLayers);
    It.AddFilter_Method(eProcessAll);
    Prim := It.FirstPCBObject;
    While Prim <> Nil Do
    Begin
        Case Prim.ObjectId Of
            eTrackObject     : nTrack  := nTrack + 1;
            eViaObject       : nVia    := nVia + 1;
            ePadObject       : nPad    := nPad + 1;
            eRegionObject    : nRegion := nRegion + 1;
            eComponentObject :
                Begin
                    nComp := nComp + 1;
                    Try
                        Comp := Prim;
                        AddUnique(Desigs, Comp.Name.Text);
                    Except
                    End;
                End;
        Else
            nOther := nOther + 1;
        End;

        Try
            If Prim.Net <> Nil Then
            Begin
                NetName := Prim.Net.Name;
                AddUnique(Nets, NetName);
            End;
        Except
        End;

        Prim := It.NextPCBObject;
    End;
    Board.BoardIterator_Destroy(It);

    Say(Tag + '_tracks='      + IntToStr(nTrack));
    Say(Tag + '_vias='        + IntToStr(nVia));
    Say(Tag + '_pads='        + IntToStr(nPad));
    Say(Tag + '_regions='     + IntToStr(nRegion));
    Say(Tag + '_components='  + IntToStr(nComp));
    Say(Tag + '_designators=' + JoinList(Desigs));
    Say(Tag + '_nets='        + IntToStr(Nets.Count));
    If Nets.Count > 0 Then
        Say(Tag + '_net_names=' + JoinList(Nets));

    If ExpectedPorts > 0 Then
    Begin
        Say(Tag + '_ports_expected=' + IntToStr(ExpectedPorts));
        If (nComp = ExpectedPorts) And (Desigs.Count = ExpectedPorts) Then
            Say(Tag + '_ports_ok=1')
        Else
        Begin
            Say(Tag + '_ports_ok=0');
            AllOk := False;
        End;
    End;

    Desigs.Free;
    Nets.Free;
End;

Procedure VerifyGenerated;
Var
    P             : TStringList;
    ExpectedPorts : Integer;
    NoChip        : Boolean;
Begin
    Rpt := TStringList.Create;
    Rpt.Add('stage=start');
    Rpt.SaveToFile(OutPath);
    AllOk := True;

    ExpectedPorts := 2;
    NoChip := False;
    P := TStringList.Create;
    Try
        P.LoadFromFile(ParamPath);
        ExpectedPorts := Round(ParamOf(P, 'port_count', 2.0));
        NoChip := ParamOf(P, 'no_chip', 0.0) > 0.5;
    Except
    End;
    P.Free;

    CheckOne('package.PcbDoc', 'package', ExpectedPorts);
    If NoChip Then
        Say('chip=skipped')
    Else
        CheckOne('chip.PcbDoc', 'chip', 0);

    If AllOk Then
        Say('ok=1')
    Else
        Say('ok=0');
    Say('stage=end');
End;

End.
